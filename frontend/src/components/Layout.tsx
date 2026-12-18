import { NavLink, Outlet } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { useLiveEvents } from "../hooks/useLiveEvents";

export const MODULES = [
  { path: "/", label: "Portfolio", end: true },
  { path: "/agents", label: "Agent Control Center" },
  { path: "/development", label: "Development" },
  { path: "/approvals", label: "Approvals" },
  { path: "/history", label: "Execution History" },
  { path: "/analytics", label: "Analytics" },
] as const;

export function Layout() {
  const { user, logout } = useAuth();
  const { status } = useLiveEvents(undefined, 1);
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">AI Engineering<br /><span>Command Center</span></div>
        <nav>
          {MODULES.map((m) => (
            <NavLink key={m.path} to={m.path} end={"end" in m ? m.end : false}>{m.label}</NavLink>
          ))}
        </nav>
        <div className="sidebar-foot">
          <span className={`dot ${status}`} title={`Live updates: ${status}`} /> Live {status}
        </div>
      </aside>
      <div className="main">
        <header className="topbar">
          <span />
          <span className="user">{user?.display_name} · {user?.role}
            <button className="link" onClick={logout}>Sign out</button></span>
        </header>
        <main className="content"><Outlet /></main>
      </div>
    </div>
  );
}
