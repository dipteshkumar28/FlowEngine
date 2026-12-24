import {
  LayoutDashboard,
  LogOut,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  UserRound,
  UsersRound,
} from "lucide-react";
import { useState } from "react";
import { Link, NavLink, Outlet, useParams } from "react-router-dom";
import Avatar from "../components/Avatar";
import Brand from "../components/Brand";
import WorkspaceSwitch from "../components/WorkspaceSwitch";
import NotificationBell from "../components/NotificationBell";
import { useTenantQuery } from "../services/workspaces";

const links = [
  ["/dashboard", "Dashboard", LayoutDashboard],
  ["/profile", "Profile", UserRound],
  ["/settings", "Settings", Settings],
];

export default function Workspace({ account, signOut }) {
  const { workspaceId } = useParams();
  const workspaces = useTenantQuery(account, "/workspaces");
  const active = workspaces.data?.find((workspace) => workspace.id === workspaceId);
  const [collapsed, setCollapsed] = useState(
    () => localStorage.getItem("flowengine-sidebar") === "collapsed",
  );
  const Toggle = collapsed ? PanelLeftOpen : PanelLeftClose;
  function toggleSidebar() {
    setCollapsed(!collapsed);
    localStorage.setItem(
      "flowengine-sidebar",
      collapsed ? "expanded" : "collapsed",
    );
  }

  return (
    <div className={"workspace" + (collapsed ? " collapsed" : "")}>
      <aside className="sidebar">
        <Brand compact={collapsed} />
        <WorkspaceSwitch account={account} collapsed={collapsed} />
        <nav aria-label="Workspace">
          {links.map(([path, label, Icon]) => (
            <NavLink key={path} to={path} title={label} aria-label={label}>
              <Icon size={17} /> {!collapsed && <span>{label}</span>}
            </NavLink>
          ))}
          {active?.kind === "COMPANY" && ["OWNER", "ADMIN"].includes(active.role) && (
            <NavLink to={`/workspaces/${active.id}/people`} title="People" aria-label="People">
              <UsersRound size={17} /> {!collapsed && <span>People</span>}
            </NavLink>
          )}
        </nav>
        <div className="sidebar-bottom">
          <Link
            to="/profile"
            className="account-link"
            aria-label="Your profile"
          >
            <Avatar account={account} size={30} />{" "}
            {!collapsed && <span>{account.name}</span>}
          </Link>
          <button
            type="button"
            className="sidebar-control"
            onClick={signOut}
            title="Sign out"
            aria-label="Sign out"
          >
            <LogOut size={17} /> {!collapsed && <span>Sign out</span>}
          </button>
        </div>
      </aside>
      <div className="workspace-content">
        <header className="topbar">
          <button
            type="button"
            className="icon-button"
            onClick={toggleSidebar}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            <Toggle size={18} />
          </button>
          <span>Workspace</span>
          <NotificationBell account={account} />
        </header>
        <main className="workspace-main">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
