import { Workflow } from "lucide-react";
import { Link } from "react-router-dom";

export default function Brand({ compact = false }) {
  return (
    <Link className="brand" to="/" aria-label="FlowEngine home">
      <span className="brand-icon">
        <Workflow size={19} />
      </span>
      {!compact && <span className="brand-name">FlowEngine</span>}
    </Link>
  );
}
