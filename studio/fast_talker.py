"""
Fast decode loop for the Qwen3-TTS talker.

The stock path runs, for every audio frame (12.5 per second of audio):
  1 talker step (28 layers) through HF `generate`, plus
  a nested HF `generate()` of the code predictor for 15 more codes.
That is ~16 Python-driven forward passes per frame, so the GPU mostly idles
waiting on kernel launches.

This module replaces `model.talker.generate` *on a loaded model instance*
(no library file is modified) with:
  * a static, preallocated KV cache for both talker and code predictor,
  * the whole frame (15 predictor sub-steps + 1 talker step + sampling)
    captured as ONE CUDA graph and replayed per frame,
  * on-GPU sampling with the same settings as the stock path
    (temperature, top-k, top-p, repetition penalty, suppressed tokens,
    min_new_tokens).

Weights, math and sampling distribution are the same as the original, so
output quality is unchanged (exact samples differ only because the random
numbers differ).
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from types import SimpleNamespace
from typing import Optional

import torch
import torch.nn.functional as F
from transformers.cache_utils import DynamicCache


def _rotate_half(x: torch.Tensor) -> torch.Tensor:
    h = x.shape[-1] // 2
    return torch.cat((-x[..., h:], x[..., :h]), dim=-1)


def _rope(inv_freq: torch.Tensor, pos: torch.Tensor, dtype: torch.dtype):
    """pos: [B] or [T] long -> cos/sin [..., head_dim] (fp32 math, cast like HF)."""
    freqs = pos.float()[..., None] * inv_freq.float()
    emb = torch.cat((freqs, freqs), dim=-1)
    return emb.cos().to(dtype), emb.sin().to(dtype)


class _Sampler:
    """Graph-safe sampling: temperature -> top-k -> top-p -> exponential race."""

    def __init__(self, do_sample: bool, temperature: float, top_k: int, top_p: float):
        self.do_sample = bool(do_sample)
        self.temperature = float(temperature) if temperature else 1.0
        self.top_k = int(top_k or 0)
        self.top_p = float(top_p if top_p is not None else 1.0)

    def __call__(self, logits: torch.Tensor) -> torch.Tensor:
        logits = logits.float()
        if not self.do_sample:
            return logits.argmax(-1)
        logits = logits / self.temperature
        k = self.top_k if 0 < self.top_k < logits.shape[-1] else logits.shape[-1]
        vals, idx = torch.topk(logits, k, dim=-1)  # sorted, descending
        probs = torch.softmax(vals, dim=-1)
        if self.top_p < 1.0:
            cum = probs.cumsum(-1)
            drop = (cum - probs) > self.top_p
            probs = probs.masked_fill(drop, 0.0)
        # argmax(p / Exp(1)) is an exact sample from p (graph-safe, no multinomial)
        q = torch.empty_like(probs).exponential_(1.0)
        choice = (probs / q).argmax(-1, keepdim=True)
        return idx.gather(-1, choice).squeeze(-1)


class FastTalker:
    def __init__(self, talker, max_cached_graphs: int = 1):
        self.talker = talker
        self.cfg = talker.config
        self.dev = talker.device
        self.dtype = talker.dtype

        cfg = self.cfg
        self.n_layers = cfg.num_hidden_layers
        self.n_heads = cfg.num_attention_heads
        self.n_kv = cfg.num_key_value_heads
        self.head_dim = getattr(cfg, "head_dim", cfg.hidden_size // cfg.num_attention_heads)
        self.hidden = cfg.hidden_size
        self.vocab = cfg.vocab_size
        self.n_groups = cfg.num_code_groups
        self.eos_id = cfg.codec_eos_token_id

        self.cp = talker.code_predictor
        cpc = self.cp.config
        self.cp_layers = self.cp.model.layers[: cpc.num_hidden_layers]
        self.cp_heads = cpc.num_attention_heads
        self.cp_kv = cpc.num_key_value_heads
        self.cp_head_dim = getattr(cpc, "head_dim", cpc.hidden_size // cpc.num_attention_heads)

        self.t_inv_freq = talker.model.rotary_emb.inv_freq.to(self.dev)
        self.cp_inv_freq = self.cp.model.rotary_emb.inv_freq.to(self.dev)
        rs = getattr(cfg, "rope_scaling", None) or {}
        if rs.get("rope_type", rs.get("type", "default")) != "default":
            raise NotImplementedError("FastTalker only supports default RoPE")
        cp_rs = getattr(cpc, "rope_scaling", None) or {}
        if cp_rs and cp_rs.get("rope_type", cp_rs.get("type", "default")) != "default":
            raise NotImplementedError("FastTalker only supports default RoPE")
        if getattr(cfg, "sliding_window", None) or "sliding_attention" in getattr(cpc, "layer_types", []):
            raise NotImplementedError("FastTalker does not support sliding-window attention")

        # code-predictor rope for its fixed positions 0..n_groups
        cp_pos = torch.arange(self.n_groups + 1, device=self.dev)
        self.cp_cos, self.cp_sin = _rope(self.cp_inv_freq, cp_pos, self.dtype)  # [G+1, hd]

        self._graphs: "OrderedDict[tuple, SimpleNamespace]" = OrderedDict()
        self._max_graphs = max_cached_graphs
        self._lock = threading.Lock()
        self.last_stats = {}
        self.row_limits = None  # optional per-row frame caps for the next generate() call

    # ------------------------------------------------------------------ layers
    def _talker_layers(self, x, st):
        """One decode token through the talker. x: [B,1,D]."""
        B = x.shape[0]
        cos, sin = _rope(self.t_inv_freq, st.pos, self.dtype)  # [B, hd]
        cos, sin = cos[:, None, None, :], sin[:, None, None, :]
        ar = st.arange_L[None, :]
        valid = (ar >= st.pads[:, None]) & (ar <= st.t_idx)
        mask = torch.zeros(valid.shape, dtype=self.dtype, device=self.dev).masked_fill(~valid, float("-inf"))
        mask = mask[:, None, None, :]
        for i, layer in enumerate(self.talker.model.layers):
            a = layer.self_attn
            h = layer.input_layernorm(x)
            q = a.q_norm(a.q_proj(h).view(B, 1, self.n_heads, self.head_dim)).transpose(1, 2)
            k = a.k_norm(a.k_proj(h).view(B, 1, self.n_kv, self.head_dim)).transpose(1, 2)
            v = a.v_proj(h).view(B, 1, self.n_kv, self.head_dim).transpose(1, 2)
            q = q * cos + _rotate_half(q) * sin
            k = k * cos + _rotate_half(k) * sin
            st.kc[i].index_copy_(2, st.t_idx, k)
            st.vc[i].index_copy_(2, st.t_idx, v)
            # GQA for a single query token: head h uses kv head h // n_rep, so fold
            # the n_rep query heads into the "query length" axis (exact, any backend).
            qg = q.reshape(B, self.n_kv, self.n_heads // self.n_kv, self.head_dim)
            o = F.scaled_dot_product_attention(qg, st.kc[i], st.vc[i], attn_mask=mask)
            o = o.reshape(B, 1, self.n_heads * self.head_dim)
            x = x + a.o_proj(o)
            x = x + layer.mlp(layer.post_attention_layernorm(x))
        return self.talker.model.norm(x)

    def _cp_layers(self, x, st, start: int):
        """Code-predictor tokens at positions [start, start+T). x: [B,T,d]."""
        B, T, _ = x.shape
        cos = self.cp_cos[start : start + T][None, None]
        sin = self.cp_sin[start : start + T][None, None]
        for i, layer in enumerate(self.cp_layers):
            a = layer.self_attn
            h = layer.input_layernorm(x)
            q = a.q_norm(a.q_proj(h).view(B, T, self.cp_heads, self.cp_head_dim)).transpose(1, 2)
            k = a.k_norm(a.k_proj(h).view(B, T, self.cp_kv, self.cp_head_dim)).transpose(1, 2)
            v = a.v_proj(h).view(B, T, self.cp_kv, self.cp_head_dim).transpose(1, 2)
            q = q * cos + _rotate_half(q) * sin
            k = k * cos + _rotate_half(k) * sin
            st.cpk[i][:, :, start : start + T] = k
            st.cpv[i][:, :, start : start + T] = v
            rep = self.cp_heads // self.cp_kv
            kk = st.cpk[i][:, :, : start + T].repeat_interleave(rep, dim=1)
            vv = st.cpv[i][:, :, : start + T].repeat_interleave(rep, dim=1)
            o = F.scaled_dot_product_attention(q, kk, vv, is_causal=(T > 1))
            o = o.transpose(1, 2).reshape(B, T, self.cp_heads * self.cp_head_dim)
            x = x + a.o_proj(o)
            x = x + layer.mlp(layer.post_attention_layernorm(x))
        return self.cp.model.norm(x)

    # -------------------------------------------------------------- frame step
    def _frame(self, st):
        """Body of the captured graph: one full audio frame."""
        cp = self.cp
        emb_talker = self.talker.get_input_embeddings()
        cp_emb = cp.model.codec_embedding

        code0 = st.code0
        e0 = emb_talker(code0)[:, None, :]  # [B,1,D]

        # --- code predictor: 15 sub-codes
        x = cp.small_to_mtp_projection(torch.cat([st.past_hidden, e0], dim=1))
        h = self._cp_layers(x, st, 0)
        code = st.sub_sampler(cp.lm_head[0](h[:, -1]))
        codes = [code]
        emb_sum = e0 + cp_emb[0](code)[:, None, :]
        for g in range(1, self.n_groups - 1):
            x = cp.small_to_mtp_projection(cp_emb[g - 1](code)[:, None, :])
            h = self._cp_layers(x, st, g + 1)
            code = st.sub_sampler(cp.lm_head[g](h[:, -1]))
            codes.append(code)
            emb_sum = emb_sum + cp_emb[g](code)[:, None, :]

        frame = torch.stack([code0] + codes, dim=-1)  # [B,16]
        st.hist.index_copy_(1, st.gstep, frame[:, None, :])

        # --- talker step on the summed frame embedding + text conditioning
        inp = emb_sum + st.text_all.index_select(1, st.gstep)
        hid = self._talker_layers(inp, st)
        logits = self.talker.codec_head(hid[:, 0]).float()  # [B,V]

        nxt = self._sample_code0(logits, st)
        nxt = torch.where(st.finished, torch.full_like(nxt, self.eos_id), nxt)
        st.seen.scatter_(1, nxt[:, None], True)
        st.finished |= nxt == self.eos_id

        st.code0.copy_(nxt)
        st.past_hidden.copy_(hid)
        st.t_idx += 1
        st.pos += 1
        st.gstep += 1

    def _sample_code0(self, logits, st):
        if st.rep_penalty != 1.0:
            pen = torch.where(logits < 0, logits * st.rep_penalty, logits / st.rep_penalty)
            logits = torch.where(st.seen, pen, logits)
        logits = logits + st.suppress_bias
        logits = logits.masked_fill(st.eos_onehot & st.block_eos, float("-inf"))
        return st.main_sampler(logits)

    # ------------------------------------------------------------ graph state
    def _new_state(self, B, L, key):
        d, dt = self.dev, self.dtype
        st = SimpleNamespace()
        st.key = key
        st.B, st.L = B, L
        (do_s, temp, tk, tp, rep, sub_do, sub_t, sub_k, sub_p, suppress) = key[2:]
        st.main_sampler = _Sampler(do_s, temp, tk, tp)
        st.sub_sampler = _Sampler(sub_do, sub_t, sub_k, sub_p)
        st.rep_penalty = float(rep)
        st.kc = [torch.zeros(B, self.n_kv, L, self.head_dim, device=d, dtype=dt) for _ in range(self.n_layers)]
        st.vc = [torch.zeros_like(st.kc[0]) for _ in range(self.n_layers)]
        st.cpk = [torch.zeros(B, self.cp_kv, self.n_groups + 1, self.cp_head_dim, device=d, dtype=dt)
                  for _ in self.cp_layers]
        st.cpv = [torch.zeros_like(st.cpk[0]) for _ in self.cp_layers]
        st.arange_L = torch.arange(L, device=d)
        st.pads = torch.zeros(B, dtype=torch.long, device=d)
        st.pos = torch.zeros(B, dtype=torch.long, device=d)
        st.t_idx = torch.zeros(1, dtype=torch.long, device=d)
        st.gstep = torch.zeros(1, dtype=torch.long, device=d)
        st.code0 = torch.zeros(B, dtype=torch.long, device=d)
        st.past_hidden = torch.zeros(B, 1, self.hidden, device=d, dtype=dt)
        st.text_all = torch.zeros(B, L, self.hidden, device=d, dtype=dt)
        st.hist = torch.zeros(B, L, self.n_groups, dtype=torch.long, device=d)
        st.seen = torch.zeros(B, self.vocab, dtype=torch.bool, device=d)
        st.finished = torch.zeros(B, dtype=torch.bool, device=d)
        st.block_eos = torch.zeros(1, dtype=torch.bool, device=d)
        st.eos_onehot = torch.zeros(1, self.vocab, dtype=torch.bool, device=d)
        st.eos_onehot[0, self.eos_id] = True
        st.suppress_bias = torch.zeros(self.vocab, device=d)
        if suppress:
            st.suppress_bias[list(suppress)] = float("-inf")

        # warm up on a side stream, then capture
        s = torch.cuda.Stream(device=d)
        s.wait_stream(torch.cuda.current_stream(d))
        with torch.cuda.stream(s), torch.inference_mode():
            for _ in range(2):
                self._frame(st)
        torch.cuda.current_stream(d).wait_stream(s)
        g = torch.cuda.CUDAGraph()
        with torch.inference_mode(), torch.cuda.graph(g):
            self._frame(st)
        st.graph = g
        return st

    def _get_state(self, B, L, key):
        # reuse a captured graph with the same batch/settings whose cache is big enough
        for k, st in self._graphs.items():
            if k[0] == B and k[2:] == key and L <= k[1] <= 2 * L:
                self._graphs.move_to_end(k)
                return st
        full = (B, L) + key
        while len(self._graphs) >= self._max_graphs:
            self._graphs.popitem(last=False)
            torch.cuda.empty_cache()
        st = self._new_state(B, L, full)
        self._graphs[full] = st
        return st

    def clear(self):
        self._graphs.clear()
        torch.cuda.empty_cache()

    # --------------------------------------------------------------- generate
    @torch.inference_mode()
    def generate(
        self,
        inputs_embeds: torch.Tensor,
        attention_mask: torch.Tensor,
        trailing_text_hidden: torch.Tensor,
        tts_pad_embed: torch.Tensor,
        max_new_tokens: int = 2048,
        min_new_tokens: int = 2,
        do_sample: bool = True,
        top_k: int = 50,
        top_p: float = 1.0,
        temperature: float = 0.9,
        subtalker_dosample: bool = True,
        subtalker_top_k: int = 50,
        subtalker_top_p: float = 1.0,
        subtalker_temperature: float = 0.9,
        eos_token_id: Optional[int] = None,
        repetition_penalty: float = 1.0,
        suppress_tokens=None,
        **_unused,
    ):
        """Drop-in for `talker.generate(...)` as called by Qwen3TTSForConditionalGeneration.generate."""
        with self._lock:
            return self._generate(
                inputs_embeds, attention_mask, trailing_text_hidden, tts_pad_embed,
                int(max_new_tokens), int(min_new_tokens or 0),
                (bool(do_sample), float(temperature), int(top_k or 0), float(top_p if top_p is not None else 1.0),
                 float(repetition_penalty or 1.0),
                 bool(subtalker_dosample), float(subtalker_temperature), int(subtalker_top_k or 0),
                 float(subtalker_top_p if subtalker_top_p is not None else 1.0),
                 tuple(sorted(suppress_tokens or ()))),
                eos_token_id,
            )

    def _generate(self, inputs_embeds, attention_mask, trailing, tts_pad, max_new, min_new, key, eos_token_id):
        import time

        if eos_token_id is not None and int(eos_token_id) != self.eos_id:
            raise ValueError("FastTalker: unexpected eos_token_id")
        t0 = time.perf_counter()
        B, P, _ = inputs_embeds.shape
        L = P + max_new + 1
        L = int(math.ceil(L / 256) * 256)

        # ---- prefill with the original HF forward (handles left padding + rope deltas)
        self.talker.rope_deltas = None
        cache = DynamicCache()
        out = self.talker(
            inputs_embeds=inputs_embeds,
            attention_mask=attention_mask,
            past_key_values=cache,
            use_cache=True,
            generation_step=-1,
            trailing_text_hidden=trailing,
            tts_pad_embed=tts_pad,
            output_hidden_states=False,
        )
        tc = time.perf_counter()
        st = self._get_state(B, L, key)
        t_capture = time.perf_counter() - tc
        L = st.L

        for i, layer in enumerate(cache.layers):
            st.kc[i][:, :, :P].copy_(layer.keys)
            st.vc[i][:, :, :P].copy_(layer.values)
        del cache

        pads = (attention_mask == 0).sum(dim=1).to(self.dev)
        st.pads.copy_(pads)
        st.pos.copy_(P - pads)
        st.t_idx.fill_(P)
        st.gstep.fill_(0)
        st.seen.zero_()
        st.finished.zero_()
        st.hist.zero_()
        T = trailing.shape[1]
        st.text_all[:, : min(T, L)].copy_(trailing[:, : min(T, L)])
        if T < L:
            st.text_all[:, T:] = tts_pad.reshape(1, 1, -1)
        st.past_hidden.copy_(out.past_hidden)

        # ---- first code0 from prefill logits (eager, same processing)
        st.block_eos.fill_(min_new > 0)
        logits = out.logits[:, -1].float()
        code0 = self._sample_code0(logits, st)
        st.code0.copy_(code0)
        st.seen.scatter_(1, code0[:, None], True)
        st.finished |= code0 == self.eos_id
        t_prefill = time.perf_counter() - t0

        # ---- frame loop: one graph replay per frame
        limits, self.row_limits = self.row_limits, None
        cap = torch.tensor(limits, device=self.dev) if limits and len(limits) == B else None
        n = 0
        while n < max_new:
            st.block_eos.fill_(n + 1 < min_new)
            st.graph.replay()
            n += 1
            done = st.finished if cap is None else (st.finished | (cap <= n))
            if bool(done.all()):
                break
        torch.cuda.synchronize(self.dev)

        hist = st.hist[:, :n].clone()
        unfinished = (~st.finished).nonzero().flatten().tolist()
        self.last_stats = {
            "unfinished_rows": unfinished,
            "batch": B, "prefill_len": P, "frames": n, "cache_len": L,
            "prefill_s": t_prefill, "capture_s": t_capture, "total_s": time.perf_counter() - t0,
            "hit_max": bool(unfinished),
        }

        # shape the result like HF generate's output that the caller expects
        dummy = torch.zeros(B, 1, 1, device=self.dev, dtype=self.dtype)
        hs = [((dummy,), None)] + [((dummy,), hist[:, k]) for k in range(n)]
        return SimpleNamespace(hidden_states=hs, sequences=None)


def install(tts_model) -> FastTalker:
    """Patch a loaded `Qwen3TTSModel` instance to use the fast talker loop."""
    talker = tts_model.model.talker
    fast = FastTalker(talker)
    talker.generate = fast.generate  # instance attribute; class untouched
    tts_model._fast_talker = fast
    return fast


def uninstall(tts_model) -> None:
    talker = tts_model.model.talker
    if "generate" in talker.__dict__:
        del talker.__dict__["generate"]
