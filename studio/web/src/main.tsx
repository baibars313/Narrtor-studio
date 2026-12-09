import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { QueryClientProvider } from "@tanstack/react-query";
import { Toaster } from "sonner";
import "./index.css";
import { queryClient } from "@/lib/api";
import { TooltipProvider } from "@/components/ui/misc";
import { PlayerProvider } from "@/components/player";
import { Layout } from "@/components/layout";
import Dashboard from "@/pages/dashboard";
import Library from "@/pages/library";
import BookPage from "@/pages/book";
import ChapterPage from "@/pages/chapter";
import QueuePage from "@/pages/queue";
import ActivityPage from "@/pages/activity";
import SettingsPage from "@/pages/settings";
import StatsPage from "@/pages/stats";
import PlaybookPage from "@/pages/playbook";
import ListenPage from "@/pages/listen";
import LoginPage from "@/pages/login";

if (localStorage.getItem("theme") === "light") document.documentElement.classList.remove("dark");

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <BrowserRouter>
          <Routes>
            <Route path="/listen/:token" element={<ListenPage />} />
            <Route path="/login" element={<LoginPage />} />
            <Route element={<PlayerProvider><Layout /></PlayerProvider>}>
              <Route index element={<Dashboard />} />
              <Route path="library" element={<Library />} />
              <Route path="books/:id" element={<BookPage />} />
              <Route path="chapters/:id" element={<ChapterPage />} />
              <Route path="queue" element={<QueuePage />} />
              <Route path="activity" element={<ActivityPage />} />
              <Route path="stats" element={<StatsPage />} />
              <Route path="playbook" element={<PlaybookPage />} />
              <Route path="settings" element={<SettingsPage />} />
            </Route>
          </Routes>
        </BrowserRouter>
        <Toaster richColors position="bottom-right" theme={document.documentElement.classList.contains("dark") ? "dark" : "light"} />
      </TooltipProvider>
    </QueryClientProvider>
  </StrictMode>
);
