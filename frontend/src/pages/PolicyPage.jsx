import { Link } from "react-router-dom";
import Brand from "../components/Brand";
import { PRODUCT_NAME } from "../constants/branding";

const policies = {
  "/privacy-policy": {
    title: "Privacy Policy",
    sections: [
      [
        "Account and workspace data",
        `${PRODUCT_NAME} uses your account details, profile, workspace memberships and access settings to provide sign-in and collaboration. Depending on your workflow, stored execution records can contain inputs, outputs, logs and errors. Workspace permissions govern who can see those records.`,
      ],
      [
        "Integrations and delivery",
        "Workflows can send data to destinations you configure. The destination provider handles that data under its own policies. Email services deliver account and notification messages. If enabled, Google handles reCAPTCHA and any Google sign-in or Gmail permissions you choose to grant.",
      ],
      [
        "Security and retention",
        "FlowEngine uses hashed passwords, protected session cookies, encrypted integration credentials and audit records. Retention for workflow history, logs and backups depends on the installation and its operator. Avoid placing credentials or personal data in node descriptions, sample payloads or logs unless your workflow requires it and you have permission.",
      ],
      [
        "Manage your data",
        "Use account settings to update your profile and review or revoke sessions. Use workspace controls to manage access. If you need access, correction or deletion beyond those controls, contact the operator of the FlowEngine installation or your workspace owner.",
      ],
    ],
  },
  "/candidate-privacy-policy": {
    title: "Candidate Privacy Policy",
    sections: [
      [
        "Recruiting channels",
        "This FlowEngine installation has no application form or candidate portal. If an organization invites you to apply for a FlowEngine-related role, use the recruiting channel it gives you.",
      ],
      [
        "Application data",
        "Before sending a résumé, work sample, reference or interview information, review the hiring organization's notice. That organization can tell you why it collects your information, who can see it, how long it keeps it and how to exercise your choices.",
      ],
    ],
  },
  "/terms-of-service": {
    title: "Terms of Service",
    sections: [
      [
        "Accounts and permissions",
        "Use an account you are authorized to access and protect its credentials. Only invite people and grant permissions you are authorized to manage. Workspace owners are responsible for the access they grant and the workflows they enable.",
      ],
      [
        "Workflows and third-party services",
        "Only connect systems and use data you are authorized to process. Review destination, scope and side effects before enabling a schedule or production webhook. Review failed external writes before using retry or redrive, since a retry can repeat an effect.",
      ],
      [
        "Operating the installation",
        "Availability, backups, support and retention depend on the organization operating your installation. Use the operator's published service terms for any paid or managed arrangement. Review the Code of Conduct before sharing a workspace.",
      ],
    ],
  },
  "/code-of-conduct": {
    title: "Code of Conduct",
    sections: [
      [
        "Respect the people in your workspace",
        "Treat collaborators with respect. Keep feedback focused on the work. Harassment, discrimination, threats and sharing someone's private information without permission are prohibited.",
      ],
      [
        "Use automations responsibly",
        "Use workflows only within the permissions granted to you. Do not use FlowEngine to send spam, impersonate others, access private data without authorization or disrupt systems. Protect webhook secrets and review shared workflow inputs before enabling them.",
      ],
      [
        "Raise a concern",
        "Report misuse or security concerns privately to your workspace owner or the operator of this installation. Include enough context to investigate and leave passwords, tokens and sensitive payloads out of the report.",
      ],
    ],
  },
  "/cookie-policy": {
    title: "Cookie Policy",
    sections: [
      [
        "Sign-in and security cookies",
        "FlowEngine uses HTTP-only browser, access and refresh cookies to manage sessions and protect requests. Google reCAPTCHA, when enabled on account forms, may use its own security cookie.",
      ],
      [
        "Browser storage",
        "The browser remembers your theme, sidebar layout and privacy choice. Temporary browser storage helps you finish accepting a workspace invitation.",
      ],
      [
        "Optional cookies and your choices",
        "This version of FlowEngine does not install optional analytics or marketing cookies. Use Your Privacy Choices in the footer to save or change your preference in this browser. The choice does not change sign-in or security cookies. Clearing browser storage removes the saved preference.",
      ],
    ],
  },
};

export const publicPolicies = [
  ...Object.entries(policies).map(([path, { title }]) => [path, title]),
  ["/sitemap", "Sitemap"],
];

const sitemap = [
  ["/", "Home"],
  ["/login", "Sign in"],
  ["/signup", "Create an account"],
  ["/forgot-password", "Forgot your password?"],
  ["/dashboard", "Dashboard (sign-in required)"],
  ...publicPolicies.filter(([path]) => path !== "/sitemap"),
];

export default function PolicyPage({ path }) {
  const policy = policies[path];
  return (
    <>
      <header className="public-nav">
        <Brand />
      </header>
      <main className="policy-page">
        <h1>{policy?.title || "Sitemap"}</h1>
        {policy ? (
          policy.sections.map(([title, copy]) => (
            <section key={title}>
              <h2>{title}</h2>
              <p>{copy}</p>
            </section>
          ))
        ) : (
          <ul>
            {sitemap.map(([url, label]) => (
              <li key={url}>
                <Link to={url}>{label}</Link>
              </li>
            ))}
          </ul>
        )}
      </main>
    </>
  );
}
