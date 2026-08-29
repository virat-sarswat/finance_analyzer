import { NavLink, Outlet } from "react-router-dom";
import ChatWidget from "./ChatWidget";

const links = [
  { to: "/", label: "Dashboard", end: true },
  { to: "/balance-report", label: "Balance Report" },
  { to: "/transactions", label: "Transactions" },
  { to: "/ai-categorization", label: "AI Categorization" },
  { to: "/manage-assets", label: "Manage Assets" },
  { to: "/upload-run", label: "Upload & Run" },
];

export default function Layout() {
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">Finance Analyzer</div>
        <nav>
          {links.map((l) => (
            <NavLink key={l.to} to={l.to} end={l.end} className={({ isActive }) => (isActive ? "active" : "")}>
              {l.label}
            </NavLink>
          ))}
        </nav>
      </aside>
      <main className="content">
        <Outlet />
      </main>
      <ChatWidget />
    </div>
  );
}
