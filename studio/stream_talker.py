"""
Continuous batching for the Qwen3-TTS talker ("stream" mode).

The batch loop in `fast_talker.py` runs B sentences together and waits until the longest one ends, so a
slot whose sentence has finished idles for the rest of the batch (measured on 49 h of real narration:
44% of all computed frames were thrown away). One frame step costs almost the same for 8 or for 32
sentences (34 ms vs 44 ms on an RTX 4060 Laptop), so the way to go faster is to keep many slots busy
all the time.

Here every slot runs its own sentence:
  * each row has its own cache column / RoPE position, frame counter, frame cap and temperature,
  * a row that reaches end-of-speech (or its cap) is harvested at once and the slot is refilled with the
    next sentence, whatever chapter it belongs to,
  * prompts are encoded a few at a time ahead of need ("staged"), with the library's own forward pass.

Weights, maths and the sampling distribution are the same as in the batch loop (and the stock path);
only which random numbers a sentence gets differs.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from types import SimpleNamespace

import torch
import torch.nn.functional as F
from transformers.cache_utils import DynamicCache

from .fast_talker import FastTalker, _Sampler, _rope, _rotate_half

log = logging.getLogger("studio.stream")


class Captured(Exception):
    """Raised inside the library's generate() to hand the talker inputs it built back to us."""


class StreamTalker(FastTalker):
    PREFILL_MAX = 12  # prompts encoded per forward pass
    PREFILL_MIN = 6   # encode a few ahead, so the next finished rows are refilled without a forward pass

    def __init__(self, talker):
        super().__init__(talker)
        self._st = None           # the one stream state (graph + caches) kept between sessions
        self._capture = None      # dict while we are capturing talker.generate arguments
        self.stream_stats = None
        # bytes of KV cache per cache column of one row (both talker caches, all layers)
        self.col_bytes = self.n_layers * 2 * self.n_kv * self.head_dim * torch.finfo(self.dtype).bits // 8

    # talker.generate on the model instance: capture the inputs, or run the classic batch loop
    def generate(self, *args, **kw):
        if self._capture is not None:
            self._capture.update(kw)
            raise Captured()
        return super().generate(*args, **kw)

    def clear(self):
        self._st = None
        super().clear()

    # ------------------------------------------------------------------ layers
    def _row_layers(self, x, st):
        """One decode token per row through the talker; every row writes at its own cache column."""
        B = x.shape[0]
        cos, sin = _rope(self.t_inv_freq, st.col, self.dtype)  # position == column (prompts are stored unpadded)
        cos, sin = cos[:, None, None, :], sin[:, None, None, :]
        valid = st.arange_L[None, :] <= st.col[:, None]
        mask = torch.zeros(valid.shape, dtype=self.dtype, device=self.dev).masked_fill(~valid, float("-inf"))
        mask = mask[:, None, None, :]
        at = st.col[:, None, None, None].expand(B, self.n_kv, 1, self.head_dim)
        for i, layer in enumerate(self.talker.model.layers):
            a = layer.self_attn
            h = layer.input_layernorm(x)
            q = a.q_norm(a.q_proj(h).view(B, 1, self.n_heads, self.head_dim)).transpose(1, 2)
            k = a.k_norm(a.k_proj(h).view(B, 1, self.n_kv, self.head_dim)).transpose(1, 2)
            v = a.v_proj(h).view(B, 1, self.n_kv, self.head_dim).transpose(1, 2)
            q = q * cos + _rotate_half(q) * sin
            k = k * cos + _rotate_half(k) * sin
            st.kc[i].scatter_(2, at, k)
            st.vc[i].scatter_(2, at, v)
            qg = q.reshape(B, self.n_kv, self.n_heads // self.n_kv, self.head_dim)
            o = F.scaled_dot_product_attention(qg, st.kc[i], st.vc[i], attn_mask=mask)
            o = o.reshape(B, 1, self.n_heads * self.head_dim)
            x = x + a.o_proj(o)
            x = x + layer.mlp(layer.post_attention_layernorm(x))
        return self.talker.model.norm(x)

    def _pick(self, logits, st, block):
        """Next first-codebook token per row: same processing order as the batch loop / HF generate."""
        if st.rep_penalty != 1.0:
            pen = torch.where(logits < 0, logits * st.rep_penalty, logits / st.rep_penalty)
            logits = torch.where(st.seen, pen, logits)
        logits = logits + st.suppress_bias
        logits = logits.masked_fill(st.eos_onehot & block[:, None], float("-inf"))
        return st.main_sampler(logits / st.temp)

    # -------------------------------------------------------------- frame step
    def _sframe(self, st):
        """Body of the captured graph: one audio frame for every row."""
        cp = self.cp
        emb_talker = self.talker.get_input_embeddings()
        cp_emb = cp.model.codec_embedding
        B = st.B

        code0 = st.code0
        e0 = emb_talker(code0)[:, None, :]

        # --- code predictor: the 15 fine codes of this frame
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
        gi = st.g.clamp(max=st.L - 1)
        st.hist.scatter_(1, gi[:, None, None].expand(B, 1, self.n_groups), frame[:, None, :])

        # --- talker step (non-streaming mode: the text is in the prompt, every step adds the pad embedding)
        hid = self._row_layers(emb_sum + st.pad_embed, st)
        logits = self.talker.codec_head(hid[:, 0]).float()

        nxt = self._pick(logits, st, (st.g + 1) < st.min_new)
        nxt = torch.where(st.finished, torch.full_like(nxt, self.eos_id), nxt)
        st.seen.scatter_(1, nxt[:, None], True)
        st.finished |= nxt == self.eos_id

        st.code0.copy_(nxt)
        st.past_hidden.copy_(hid)
        st.col.copy_((st.col + 1).clamp(max=st.L - 1))
        st.g += 1
        st.done.copy_(st.active & (st.finished | (st.g >= st.cap)))

    # ------------------------------------------------------------ graph state
    def _new_stream_state(self, B, L, key):
        d, dt = self.dev, self.dtype
        (do_s, tk, tp, rep, sub_do, sub_t, sub_k, sub_p, suppress, min_new) = key
        st = SimpleNamespace(B=B, L=L, key=key)
        st.main_sampler = _Sampler(do_s, 1.0, tk, tp)  # the temperature is per row: st.temp
        st.sub_sampler = _Sampler(sub_do, sub_t, sub_k, sub_p)
        st.rep_penalty = float(rep)
        st.min_new = int(min_new)
        st.kc = [torch.zeros(B, self.n_kv, L, self.head_dim, device=d, dtype=dt) for _ in range(self.n_layers)]
        st.vc = [torch.zeros_like(st.kc[0]) for _ in range(self.n_layers)]
        st.cpk = [torch.zeros(B, self.cp_kv, self.n_groups + 1, self.cp_head_dim, device=d, dtype=dt)
                  for _ in self.cp_layers]
        st.cpv = [torch.zeros_like(st.cpk[0]) for _ in self.cp_layers]
        st.arange_L = torch.arange(L, device=d)
        st.col = torch.zeros(B, dtype=torch.long, device=d)    # cache column (= position) the row writes next
        st.g = torch.zeros(B, dtype=torch.long, device=d)      # frames made so far
        st.cap = torch.ones(B, dtype=torch.long, device=d)     # frame cap of the row's sentence
        st.temp = torch.ones(B, 1, device=d)
        st.code0 = torch.zeros(B, dtype=torch.long, device=d)
        st.past_hidden = torch.zeros(B, 1, self.hidden, device=d, dtype=dt)
        st.pad_embed = torch.zeros(1, 1, self.hidden, device=d, dtype=dt)
        st.hist = torch.zeros(B, L, self.n_groups, dtype=torch.long, device=d)
        st.seen = torch.zeros(B, self.vocab, dtype=torch.bool, device=d)
        st.finished = torch.ones(B, dtype=torch.bool, device=d)
        st.active = torch.zeros(B, dtype=torch.bool, device=d)
        st.done = torch.zeros(B, dtype=torch.bool, device=d)
        st.eos_onehot = torch.zeros(1, self.vocab, dtype=torch.bool, device=d)
        st.eos_onehot[0, self.eos_id] = True
        st.suppress_bias = torch.zeros(self.vocab, device=d)
        if suppress:
            st.suppress_bias[list(suppress)] = float("-inf")

        s = torch.cuda.Stream(device=d)
        s.wait_stream(torch.cuda.current_stream(d))
        with torch.cuda.stream(s), torch.inference_mode():
            for _ in range(2):
                self._sframe(st)
        torch.cuda.current_stream(d).wait_stream(s)
        g = torch.cuda.CUDAGraph()
        with torch.inference_mode(), torch.cuda.graph(g):
            self._sframe(st)
        st.graph = g
        return st

    def state(self, B, L, key):
        st = self._st
        if st is not None and st.B == B and st.L == L and st.key == key:
            return st
        self._st = st = None
        self._graphs.clear()
        torch.cuda.empty_cache()
        t = time.perf_counter()
        self._st = st = self._new_stream_state(B, L, key)
        log.info("stream state: %d slots x %d columns (%.0f MB), captured in %.2fs",
                 B, L, B * L * self.col_bytes / 2**20, time.perf_counter() - t)
        return st

    @staticmethod
    def _reset(st):
        st.active.zero_(); st.done.zero_(); st.finished.fill_(True)
        st.col.zero_(); st.g.zero_(); st.cap.fill_(1); st.seen.zero_(); st.code0.zero_()

    # ------------------------------------------------------------------ prompts
    def prefill(self, args: dict):
        """Encode k prompts with the library's own forward (it handles left padding and positions)."""
        emb, am = args["inputs_embeds"], args["attention_mask"]
        trailing = args["trailing_text_hidden"]
        if trailing.shape[1] != 1:
            raise NotImplementedError("stream mode needs non_streaming_mode=True (all text in the prompt)")
        self.talker.rope_deltas = None
        cache = DynamicCache()
        out = self.talker(inputs_embeds=emb, attention_mask=am, past_key_values=cache, use_cache=True,
                          generation_step=-1, trailing_text_hidden=trailing, tts_pad_embed=args["tts_pad_embed"],
                          output_hidden_states=False)
        return SimpleNamespace(layers=[(l.keys, l.values) for l in cache.layers], P=int(emb.shape[1]),
                               pads=(am == 0).sum(dim=1).tolist(), logits=out.logits[:, -1].float(),
                               past_hidden=out.past_hidden, pad_embed=args["tts_pad_embed"])

    def _load_row(self, st, b, pre, j, cap, temp):
        """Put staged prompt j into slot b: its KV at columns [0, n), first code sampled from the prompt logits."""
        pad, P = pre.pads[j], pre.P
        n = P - pad
        for i, (k, v) in enumerate(pre.layers):
            st.kc[i][b, :, :n].copy_(k[j, :, pad:P])
            st.vc[i][b, :, :n].copy_(v[j, :, pad:P])
        st.col[b] = n
        st.g[b] = 0
        st.cap[b] = int(cap)
        st.temp[b, 0] = float(temp)
        st.seen[b].zero_()
        st.finished[b] = False
        st.done[b] = False
        st.pad_embed.copy_(pre.pad_embed.reshape(1, 1, -1))
        # first code0 from the prompt logits, processed exactly like an in-graph step (EOS blocked: min_new > 0)
        logits = pre.logits[j : j + 1] + st.suppress_bias
        if st.min_new > 0:
            logits = logits.masked_fill(st.eos_onehot, float("-inf"))
        code0 = st.main_sampler(logits / float(temp))
        st.code0[b] = code0[0]
        st.seen[b, code0[0]] = True
        st.past_hidden[b].copy_(pre.past_hidden[j])
        st.active[b] = True

    def fits(self, L, prompt_len, cap):
        """Frame cap this sentence gets in a cache of L columns, or None when it needs a longer cache.
        The cap is a runaway guard (1.6x the expected length + 40 frames); it may be trimmed to 1.35x to fit."""
        room = L - prompt_len - 2
        return int(min(cap, room)) if room >= (cap - 40) * 1.35 / 1.6 + 40 else None

    # --------------------------------------------------------------------- loop
    @torch.inference_mode()
    def run(self, B, L, key, take, prep, emit, exhausted, control=None, giveback=None, solo=None):
        """
        Keep B slots busy until the source is dry (or control() says stop).

          take(n)        -> up to n new jobs, [] when none are available right now
          prep(jobs)     -> (jobs, args, caps, temps): library inputs for the prompts that could be built
          emit(job, codes, unfinished)   one finished sentence: codes [T,16] (long, on the GPU)
          exhausted()    -> True when no job will come any more (checked only while nothing is running)
          control()      -> "run" | "drain" (finish what is running, take nothing new) | "abort"
          giveback(jobs) jobs that were taken but not run (drain/abort/error)
          solo(job)      run one sentence that is too long for this cache on its own (rare); without it, or
                         when that happens often, the pass ends with stats.grow = the cache length it needs.
                         Also used when a retried sentence (job.tries > 0) runs into a cap that was trimmed to fit.
        """
        st = self.state(B, L, key)
        self._reset(st)
        slots: list = [None] * B
        cut = [False] * B   # the row's frame cap was trimmed to fit the cache
        staged: deque = deque()
        out: list = []
        wide: list = []
        s = SimpleNamespace(solo=0, B=B, L=L, frames=0, slot_frames=0, rows=0, row_frames=0, unfinished=0, t_step=0.0,
                            t_prefill=0.0, t_emit=0.0, t0=time.perf_counter(), grow=0, mode="run")
        self.stream_stats = s
        try:
            while True:
                if control is not None and s.frames % 8 == 0:
                    m = control()
                    if m == "abort":
                        s.mode = m
                        break
                    s.mode = "drain" if (m == "drain" or s.grow) else "run"
                free = [b for b in range(B) if slots[b] is None]
                if free and s.mode == "run":
                    t = time.perf_counter()
                    while free and s.mode == "run":
                        if not staged:  # encode the next few prompts (one batch of staged prompts alive at a time)
                            jobs = take(min(self.PREFILL_MAX, max(len(free), self.PREFILL_MIN)))
                            if not jobs:
                                break
                            jobs, args, caps, temps = prep(jobs)
                            if not jobs:
                                continue
                            pre = self.prefill(args)
                            for j, job in enumerate(jobs):
                                cap = self.fits(L, pre.P - pre.pads[j], caps[j])
                                if cap is not None:
                                    staged.append((pre, j, job, cap, temps[j], cap < int(caps[j])))
                                elif solo is not None and s.solo < max(3, 0.03 * (s.rows + len(staged) + B)):
                                    wide.append(job)  # rare very long sentence: runs alone, below
                                else:  # many long sentences: finish this pass, then use a longer cache
                                    s.grow = max(s.grow, pre.P - pre.pads[j] + int(caps[j]) + 2)
                                    s.mode = "drain"
                                    if giveback:
                                        giveback(jobs[j:])
                                    break
                            del pre
                            while wide:
                                solo(wide[0])
                                wide.pop(0)
                                s.solo += 1
                        while free and staged:
                            pre, j, job, cap, temp, trimmed = staged.popleft()
                            b = free.pop(0)
                            self._load_row(st, b, pre, j, cap, temp)
                            slots[b], cut[b] = job, trimmed
                            del pre
                    s.t_prefill += time.perf_counter() - t
                if s.mode != "run" and staged:
                    if giveback:
                        giveback([x[2] for x in staged])
                    staged.clear()
                active = B - slots.count(None)
                if active == 0:
                    if s.mode != "run" or exhausted():
                        break
                    time.sleep(0.02)
                    continue

                t = time.perf_counter()
                st.graph.replay()
                idx = st.done.nonzero().flatten()  # waits for the frame
                s.t_step += time.perf_counter() - t
                s.frames += 1
                s.slot_frames += active
                if idx.numel():
                    t = time.perf_counter()
                    rows, gs, fin = idx.tolist(), st.g[idx].tolist(), st.finished[idx].tolist()
                    for b, n, f in zip(rows, gs, fin):
                        if not f and cut[b] and solo is not None and getattr(slots[b], "tries", 0) > 0:
                            wide.append(slots[b])   # cut twice by a trimmed cap: it gets its full budget on its own
                        else:
                            out.append((slots[b], st.hist[b, :n].clone(), not f))
                        slots[b] = None
                    st.active[idx] = False
                    st.finished[idx] = True
                    st.done[idx] = False
                    while out:
                        job, codes, unfinished = out[0]
                        emit(job, codes, unfinished)
                        out.pop(0)
                        s.rows += 1
                        s.row_frames += int(codes.shape[0])
                        s.unfinished += int(unfinished)
                    while wide:
                        solo(wide[0])
                        wide.pop(0)
                        s.solo += 1
                    s.t_emit += time.perf_counter() - t
        finally:
            left = [j for j in slots if j is not None] + [x[2] for x in staged] + [x[0] for x in out] + wide
            if left and giveback:
                giveback(left)
            self._reset(st)
            s.seconds = time.perf_counter() - s.t0
        return s


def install(tts_model) -> StreamTalker:
    """Patch a loaded `Qwen3TTSModel` instance: stream mode plus the classic batch loop (same object)."""
    talker = tts_model.model.talker
    st = StreamTalker(talker)
    talker.generate = st.generate  # instance attribute; class untouched
    tts_model._fast_talker = st
    return st
