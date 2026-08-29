import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import "./theme.css";
import Layout from "./components/Layout";
import Dashboard from "./pages/Dashboard";
import BalanceReport from "./pages/BalanceReport";
import Transactions from "./pages/Transactions";
import AiCategorization from "./pages/AiCategorization";
import ManageAssets from "./pages/ManageAssets";
import UploadRun from "./pages/UploadRun";

const queryClient = new QueryClient();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route element={<Layout />}>
            <Route path="/" element={<Dashboard />} />
            <Route path="/balance-report" element={<BalanceReport />} />
            <Route path="/transactions" element={<Transactions />} />
            <Route path="/ai-categorization" element={<AiCategorization />} />
            <Route path="/manage-assets" element={<ManageAssets />} />
            <Route path="/upload-run" element={<UploadRun />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
