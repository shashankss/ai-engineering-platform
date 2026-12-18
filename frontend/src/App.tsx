import { Navigate, Route, Routes } from "react-router-dom";
import { useAuth } from "./auth/AuthContext";
import { Layout } from "./components/Layout";
import { LoginPage } from "./pages/LoginPage";
import { PlaceholderPage } from "./pages/PlaceholderPage";
import { PortfolioPage } from "./pages/PortfolioPage";
import { ProjectPage } from "./pages/ProjectPage";

export function App() {
  const { token, user, loading } = useAuth();
  if (token && loading) return <p className="center">Loading…</p>;
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route element={user ? <Layout /> : <Navigate to="/login" replace />}>
        <Route index element={<PortfolioPage />} />
        <Route path="projects/:id" element={<ProjectPage />} />
        <Route path="agents" element={<PlaceholderPage title="Agent Control Center" phase={3}
          description="Available agents, active executions, assignments, current activity, model in use, retries and errors." />} />
        <Route path="development" element={<PlaceholderPage title="Development Workspace" phase={5}
          description="Repositories, branches, commits, pull requests, build status and test results." />} />
        <Route path="approvals" element={<PlaceholderPage title="Approval Center" phase={3}
          description="Architecture, code review, security, release and deployment approvals. Only humans can decide." />} />
        <Route path="history" element={<PlaceholderPage title="Execution History" phase={4}
          description="Agent messages, tool invocations, artifacts, status transitions, durations, model usage and cost." />} />
        <Route path="analytics" element={<PlaceholderPage title="Analytics" phase={6}
          description="Progress, task completion, agent productivity, defect trends, model consumption and cycle time." />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
