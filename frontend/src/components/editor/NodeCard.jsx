import { Handle, Position, useUpdateNodeInternals } from "@xyflow/react";
import {
  Archive,
  ArrowRight,
  BadgeCheck,
  Bell,
  Book,
  Braces,
  Bug,
  Calculator,
  CalendarClock,
  CaseSensitive,
  CircleDot,
  ClipboardList,
  Clock,
  CreditCard,
  Code,
  CodeXml,
  CopyMinus,
  Diff,
  Database,
  FileText,
  Folder,
  Filter,
  GitBranch,
  Github,
  GitMerge,
  Globe,
  Hash,
  Inbox,
  Layers,
  ListFilter,
  ListMinus,
  ListPlus,
  LockKeyhole,
  Map,
  MessageCircle,
  Network,
  Octagon,
  Pencil,
  Play,
  Plug,
  Plus,
  Regex,
  Repeat2,
  Route,
  Rss,
  ScrollText,
  ShoppingBag,
  Sigma,
  Split,
  Table,
  TriangleAlert,
  Type,
  Users,
  Zap,
} from "lucide-react";
import { useEffect } from "react";

const icons = {
  Archive,
  ArrowRight,
  BadgeCheck,
  Bell,
  Book,
  Braces,
  Bug,
  Calculator,
  CalendarClock,
  CaseSensitive,
  CircleDot,
  ClipboardList,
  Clock,
  CreditCard,
  Code,
  CodeXml,
  CopyMinus,
  Diff,
  Database,
  FileText,
  Folder,
  Filter,
  GitBranch,
  Github,
  GitMerge,
  Globe,
  Hash,
  Inbox,
  Layers,
  ListFilter,
  ListMinus,
  ListPlus,
  LockKeyhole,
  Map,
  MessageCircle,
  Network,
  Octagon,
  Pencil,
  Play,
  Plug,
  Regex,
  Repeat2,
  Route,
  Rss,
  ScrollText,
  ShoppingBag,
  Sigma,
  Split,
  Table,
  TriangleAlert,
  Type,
  Users,
  Zap,
};

export function NodeIcon({ spec, size = 20 }) {
  const Icon = icons[spec?.icon] || CircleDot;
  return <Icon size={size} aria-hidden="true" />;
}

export function outputPorts(spec, parameters = {}) {
  const key = spec.dynamic_ports;
  if (!key) return spec.outputs;
  const value = parameters[key] ?? spec.configuration_schema[key].default;
  const count =
    key === "branches"
      ? Number.isInteger(value)
        ? value
        : 0
      : Array.isArray(value)
        ? value.length
        : 0;
  const prefix = { branches: "branch", cases: "case", conditions: "path" }[key];
  return [
    ...spec.outputs,
    ...Array.from(
      { length: Math.max(0, Math.min(8, count)) },
      (_, index) => prefix + "-" + (index + 1),
    ),
  ];
}

export default function NodeCard({ id, data, selected }) {
  const { node, spec, status, addNode, editable } = data;
  const outputs = outputPorts(spec, node.parameters);
  const ports = outputs.join(",");
  const updateNodeInternals = useUpdateNodeInternals();
  useEffect(() => {
    updateNodeInternals(id);
  }, [id, ports, updateNodeInternals]);
  return (
    <div
      className={"editor-node" + (selected ? " editor-node-selected" : "")}
      data-status={status || ""}
    >
      {!spec.trigger && (
        <Handle
          type="target"
          position={Position.Left}
          id="input"
          isConnectable={editable}
        />
      )}
      <div className="editor-node-icon" data-category={spec.category}>
        <NodeIcon spec={spec} size={24} />
      </div>
      <div className="editor-node-label">
        <strong>{node.label || spec.label}</strong>
        <small>
          {status?.replaceAll("_", " ").toLowerCase() || spec.category}
        </small>
      </div>
      {outputs.map((port, index) => {
        const top = ((index + 1) * 100) / (outputs.length + 1) + "%";
        return (
          <div key={port}>
            <Handle
              type="source"
              position={Position.Right}
              id={port}
              style={{ top }}
              isConnectable={editable}
              title={port}
            />
            {editable && (
              <button
                type="button"
                className="nodrag nopan editor-add-port"
                style={{ top }}
                title={"Add node from " + port}
                aria-label={
                  "Add node from " + (node.label || spec.label) + " " + port
                }
                onClick={(event) => {
                  event.stopPropagation();
                  addNode(id, port);
                }}
              >
                {outputs.length > 1 && <small>{port}</small>}
                <Plus size={13} />
              </button>
            )}
          </div>
        );
      })}
    </div>
  );
}
