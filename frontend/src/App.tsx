import { Navigate, Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import AnalysisLayout from "./components/AnalysisLayout";
import Overview from "./pages/Overview";
import NewAnalysis from "./pages/NewAnalysis";
import Analyses from "./pages/Analyses";
import MigrationExplorer from "./pages/MigrationExplorer";
import DependencyExplorer from "./pages/DependencyExplorer";
import RiskAnalysis from "./pages/RiskAnalysis";
import Compatibility from "./pages/Compatibility";
import Investigation from "./pages/Investigation";
import ReportPage from "./pages/ReportPage";
import Settings from "./pages/Settings";
import Home from "./pages/Home";
import Admin from "./pages/Admin";

export default function App() {
  return (
    <Routes>
      <Route index element={<Home />} />
      <Route element={<Layout />}>
        <Route path="overview" element={<Overview />} />
        <Route path="new" element={<NewAnalysis />} />
        <Route path="analyses" element={<Analyses />} />
        <Route path="analyses/:id" element={<AnalysisLayout />}>
          <Route index element={<Navigate to="risk" replace />} />
          <Route path="migrations" element={<MigrationExplorer />} />
          <Route path="dependencies" element={<DependencyExplorer />} />
          <Route path="risk" element={<RiskAnalysis />} />
          <Route path="compatibility" element={<Compatibility />} />
          <Route path="investigation" element={<Investigation />} />
          <Route path="report" element={<ReportPage />} />
        </Route>
        <Route path="settings" element={<Settings />} />
        <Route path="admin" element={<Admin />} />
        <Route path="*" element={<div className="p-6 text-muted">Page not found.</div>} />
      </Route>
    </Routes>
  );
}
