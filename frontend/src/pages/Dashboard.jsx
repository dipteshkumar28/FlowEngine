import { Building2, ChevronRight, UserRound } from "lucide-react";
import { Link, Navigate } from "react-router-dom";
import { errorMessage } from "../services/api";
import { useTenantQuery } from "../services/workspaces";
import { pendingInvitation } from "./Invitation";
import DashboardAnalytics from "../components/DashboardAnalytics";

export default function Dashboard({ account }) {
  const workspaces = useTenantQuery(account, "/workspaces");
  if (pendingInvitation()) return <Navigate replace to="/invitation" />;
  return (
    <>
      <div className="section-heading">
        <div>
          <h1>Dashboard</h1>
          <p className="intro">Welcome, {account.name}.</p>
        </div>
        <div className="actions">
          <Link className="button primary" to="/workspaces/new">
            <UserRound size={16} aria-hidden="true" /> Create Personal workspace
          </Link>
          <Link className="button" to="/workspaces/new?kind=company">
            <Building2 size={16} aria-hidden="true" /> Create Company workspace
          </Link>
        </div>
      </div>
      <DashboardAnalytics account={account} spaces={workspaces.data || []} />
      <section className="panel" aria-labelledby="dashboard-workspaces-heading">
        <h2 id="dashboard-workspaces-heading">Workspaces</h2>
        {workspaces.isPending && <p>Loading workspaces…</p>}
        {workspaces.isError && (
          <p role="alert" className="error">
            {errorMessage(workspaces.error)}
          </p>
        )}
        {workspaces.data?.length === 0 && <p>You have no workspaces yet.</p>}
        <ul className="tenant-rows">
          {workspaces.data?.map((space) => {
            const Icon = space.kind === "COMPANY" ? Building2 : UserRound;
            return (
              <li key={space.id}>
                <Link to={"/workspaces/" + space.id}>
                  <Icon size={18} />
                  <strong>{space.name}</strong>
                  <small>{space.role || "Restricted"}</small>
                  <ChevronRight size={16} />
                </Link>
              </li>
            );
          })}
        </ul>
      </section>
    </>
  );
}
