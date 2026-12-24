import {
  Background,
  BackgroundVariant,
  Controls,
  MarkerType,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import "./editor.css";
import {
  Copy,
  Download,
  History,
  Play,
  Plus,
  Redo2,
  Save,
  Trash2,
  Undo2,
  Upload,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import toast from "react-hot-toast";
import { Link, useNavigate } from "react-router-dom";
import { Fields, Modal, values } from "../TenantControls";
import { useTheme } from "../../context/Theme";
import { errorMessage, getPrivate, write } from "../../services/api";
import { useTenantAction, useTenantQuery } from "../../services/workspaces";
import {
  DataView,
  JsonInput,
  NodeInspector,
  NodeLibrary,
} from "./EditorPanels";
import Automation from "./Automation";
import Credentials from "./Credentials";
import Publication from "./Publication";
import NodeCredentials from "./NodeCredentials";
import ExecutionPanel, { useExecution } from "./ExecutionPanel";
import NodeCard, { outputPorts } from "./NodeCard";
import { useDraft } from "./useDraft";

const nodeTypes = { workflow: NodeCard };
const edgeDefaults = {
  type: "smoothstep",
  markerEnd: { type: MarkerType.ArrowClosed },
};

function exportGraph(name, graph) {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify({ format: "flowengine-1", graph }, null, 2)], {
      type: "application/json",
    }),
  );
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name.replace(/[^a-z0-9_-]+/gi, "-") + ".json";
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

function makeNode(spec, position) {
  return {
    id: crypto.randomUUID(),
    type: spec.type,
    version: spec.version,
    label: "",
    position,
    parameters: {},
    settings: { timeout: null, retries: 0, on_error: "FAIL" },
  };
}

function makeEdge(source, target, port = "main") {
  return { id: crypto.randomUUID(), source, target, sourceHandle: port };
}

function duplicateSelection(graph, selection) {
  const copies = new Map();
  graph.nodes
    .filter((node) => selection.includes(node.id))
    .forEach((node) => {
      copies.set(node.id, {
        ...node,
        id: crypto.randomUUID(),
        position: { x: node.position.x + 45, y: node.position.y + 45 },
      });
    });
  return {
    ...graph,
    nodes: [...graph.nodes, ...copies.values()],
    edges: [
      ...graph.edges,
      ...graph.edges
        .filter((edge) => copies.has(edge.source) && copies.has(edge.target))
        .map((edge) =>
          makeEdge(
            copies.get(edge.source).id,
            copies.get(edge.target).id,
            edge.sourceHandle,
          ),
        ),
    ],
  };
}

function CanvasEditor({ flow, initial, route, workspacePath, account, specs }) {
  const navigate = useNavigate();
  const canvas = useReactFlow();
  const editable = flow.role !== "VIEWER";
  const manager = ["OWNER", "ADMIN"].includes(flow.role);
  const [invalid, setInvalid] = useState([]);
  const [theme] = useTheme(account);
  const draft = useDraft(initial, route, editable, invalid.length > 0);
  const { graph, change } = draft;
  const action = useTenantAction(account);
  const specIndex = useMemo(
    () =>
      Object.fromEntries(
        specs.map((spec) => [spec.type + ":" + spec.version, spec]),
      ),
    [specs],
  );
  const [selected, setSelected] = useState([]);
  const [selectedEdges, setSelectedEdges] = useState([]);
  const [inspectId, setInspectId] = useState(null);
  const [moving, setMoving] = useState({});
  const [measurements, setMeasurements] = useState({});
  const [library, setLibrary] = useState(
    editable && initial.graph.nodes.length === 0,
  );
  const [source, setSource] = useState(null);
  const [modal, setModal] = useState("");
  const [preview, setPreview] = useState(null);
  const linkedExecution =
    new URLSearchParams(window.location.search).get("execution") || "";
  const requestedExecution = /^[0-9a-f-]{36}$/i.test(linkedExecution)
    ? linkedExecution
    : "";
  const [panel, setPanel] = useState(Boolean(requestedExecution));
  const [executionId, setExecutionId] = useState(requestedExecution);
  useEffect(() => {
    if (requestedExecution) {
      setExecutionId(requestedExecution);
      setPanel(true);
    }
  }, [requestedExecution]);
  const [sample, setSample] = useState({});
  const [sampleValid, setSampleValid] = useState(true);
  const [trigger, setTrigger] = useState("MANUAL");
  const [mode, setMode] = useState("TEST");
  const [triggerNode, setTriggerNode] = useState("");
  const [testResult, setTestResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const file = useRef(null);
  const run = useExecution(account, route, executionId);
  const versions = useTenantQuery(
    account,
    modal === "versions" ? route + "/versions" : null,
  );
  const templates = useTenantQuery(
    account,
    modal === "templates" ? "/workflow-templates" : null,
  );
  const status = Object.fromEntries(
    (run.data?.tasks || []).map((task) => [task.node_id, task.status]),
  );
  const selectedNode = graph.nodes.find((node) => node.id === inspectId);
  const specFor = (node) => specIndex[node.type + ":" + (node.version || 1)];
  const selectedSpec = selectedNode && specFor(selectedNode);

  function selectOne(id) {
    setInspectId(id);
    setSelected(id ? [id] : []);
  }

  const validateField = useCallback((name, valid) => {
    setInvalid((previous) =>
      valid
        ? previous.filter((item) => item !== name)
        : previous.includes(name)
          ? previous
          : [...previous, name],
    );
  }, []);

  const addNode = useCallback(
    (spec, position) => {
      if (!editable) return;
      const parent =
        source && graph.nodes.find((node) => node.id === source.id);
      const location =
        position ||
        (parent
          ? { x: parent.position.x + 220, y: parent.position.y + 25 }
          : canvas.screenToFlowPosition({
              x:
                Math.min(window.innerWidth - 100, 440) +
                graph.nodes.length * 18,
              y: 280 + graph.nodes.length * 18,
            }));
      const node = makeNode(spec, location);
      change((current) => ({
        ...current,
        nodes: [...current.nodes, node],
        edges:
          parent && !spec.trigger
            ? [...current.edges, makeEdge(parent.id, node.id, source.port)]
            : current.edges,
      }));
      setSource(null);
      selectOne(node.id);
    },
    [canvas, change, editable, graph.nodes, source],
  );

  function updateNode(patch) {
    change((current) => {
      const updated = { ...selectedNode, ...patch };
      return {
        ...current,
        nodes: current.nodes.map((node) =>
          node.id === updated.id ? updated : node,
        ),
        edges: current.edges.filter(
          (edge) =>
            edge.source !== updated.id ||
            outputPorts(selectedSpec, updated.parameters).includes(
              edge.sourceHandle,
            ),
        ),
      };
    });
  }

  const removeSelected = useCallback(() => {
    if (!editable || (!selected.length && !selectedEdges.length)) return;
    change((current) => ({
      ...current,
      nodes: current.nodes.filter((node) => !selected.includes(node.id)),
      edges: current.edges.filter(
        (edge) =>
          !selectedEdges.includes(edge.id) &&
          !selected.includes(edge.source) &&
          !selected.includes(edge.target),
      ),
    }));
    setInvalid((previous) =>
      previous.filter((key) => !selected.includes(key.split(":")[0])),
    );
    setSelected([]);
    setSelectedEdges([]);
  }, [change, editable, selected, selectedEdges]);

  const duplicateNodes = useCallback(() => {
    if (editable && selected.length)
      change((current) => duplicateSelection(current, selected));
  }, [change, editable, selected]);
  const historyAction = draft.moveHistory;

  useEffect(() => {
    if (!editable) return;
    function keyboard(event) {
      if (
        event.target.closest(
          "input, textarea, select, [contenteditable], dialog",
        )
      )
        return;
      const command = event.ctrlKey || event.metaKey;
      const key = event.key.toLowerCase();
      if (command && key === "z") {
        event.preventDefault();
        historyAction(event.shiftKey ? "redo" : "undo");
      }
      if (command && key === "y") {
        event.preventDefault();
        historyAction("redo");
      }
      if (command && key === "d") {
        event.preventDefault();
        duplicateNodes();
      }
      if (!command && (key === "delete" || key === "backspace")) {
        event.preventDefault();
        removeSelected();
      }
    }
    window.addEventListener("keydown", keyboard);
    return () => window.removeEventListener("keydown", keyboard);
  }, [duplicateNodes, editable, historyAction, removeSelected]);

  async function request(method, resource, data) {
    setBusy(true);
    try {
      return await write(method, route + resource, data, { private: true });
    } catch (error) {
      toast.error(errorMessage(error));
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function runFlow() {
    if (!sampleValid || invalid.length) return;
    const version = mode === "TEST" ? await draft.save() : null;
    if (mode === "TEST" && !version) return;
    const execution = await request("POST", "/executions", {
      mode,
      version: version?.number || null,
      trigger,
      node_id: triggerNode || null,
      input: sample,
    });
    if (execution) {
      setTestResult(null);
      setExecutionId(execution.id);
      setPanel(true);
    }
  }

  async function testNode() {
    setPanel(true);
    if (!sampleValid || invalid.length || !selectedNode) return;
    const result = await request("POST", "/test-node", {
      graph,
      node_id: selectedNode.id,
      input: sample,
    });
    if (result) setTestResult({ ...result, nodeId: selectedNode.id });
  }

  async function loadGraph(next) {
    if (!next || !Array.isArray(next.nodes) || !Array.isArray(next.edges)) {
      toast.error("Choose a FlowEngine workflow JSON file.");
      return;
    }
    const check = await request("POST", "/validate", next);
    if (check) {
      change(() => check.graph);
      setInvalid([]);
      setInspectId(null);
      setModal("");
      window.setTimeout(
        () => canvas.fitView({ duration: 200, padding: 0.24 }),
        0,
      );
    }
  }

  async function importFile(event) {
    const selectedFile = event.currentTarget.files[0];
    event.currentTarget.value = "";
    if (!selectedFile) return;
    if (selectedFile.size > 400000) {
      toast.error("Workflow file is too large.");
      return;
    }
    if (
      graph.nodes.length &&
      !window.confirm("Replace the canvas with the imported workflow?")
    )
      return;
    try {
      const data = JSON.parse(await selectedFile.text());
      await loadGraph(data.graph || data);
    } catch {
      toast.error("Choose a valid workflow JSON file.");
    }
  }

  async function previewVersion(number) {
    try {
      setPreview(await getPrivate(route + "/versions/" + number));
    } catch (error) {
      toast.error(errorMessage(error));
    }
  }

  function openLibrary(id, port) {
    setSource({ id, port });
    setLibrary(true);
  }

  const visibleNodes = graph.nodes.filter((node) => specFor(node));
  const canvasNodes = visibleNodes.map((node) => ({
    id: node.id,
    type: "workflow",
    position: moving[node.id] || node.position,
    measured: measurements[node.id],
    selected: selected.includes(node.id),
    data: {
      node,
      spec: specFor(node),
      editable,
      status: status[node.id],
      addNode: openLibrary,
    },
  }));
  const traced = new Map(
    (run.data?.tasks || []).map((task) => [task.node_id, task]),
  );
  const canvasEdges = graph.edges.map((edge) => {
    const sourceTask = traced.get(edge.source);
    const targetTask = traced.get(edge.target);
    const visited =
      run.data?.version === draft.saved.number &&
      !draft.dirty &&
      Object.hasOwn(sourceTask?.outputs || {}, edge.sourceHandle || "main") &&
      targetTask &&
      !["PENDING", "SKIPPED", "CANCELLED"].includes(targetTask.status);
    const running = visited && targetTask.status === "RUNNING";
    return {
      ...edge,
      targetHandle: "input",
      selected: selectedEdges.includes(edge.id),
      animated: Boolean(running),
      className: visited ? "execution-edge-traversed" : undefined,
    };
  });
  const triggerNodes = visibleNodes
    .filter((node) => specFor(node).trigger)
    .map((node) => ({ ...node, spec: specFor(node) }));

  function connect(connection) {
    if (!editable || connection.source === connection.target) return;
    const { source: from, target, sourceHandle } = connection;
    change((current) =>
      current.edges.some(
        (edge) =>
          edge.source === from &&
          edge.target === target &&
          edge.sourceHandle === sourceHandle,
      )
        ? current
        : {
            ...current,
            edges: [
              ...current.edges,
              makeEdge(from, target, sourceHandle || "main"),
            ],
          },
    );
  }

  function reconnect(previous, connection) {
    if (!editable || connection.source === connection.target) return;
    const updated = {
      id: previous.id,
      source: connection.source,
      target: connection.target,
      sourceHandle: connection.sourceHandle || "main",
    };
    change((current) =>
      current.edges.some(
        (edge) =>
          edge.id !== updated.id &&
          edge.source === updated.source &&
          edge.target === updated.target &&
          edge.sourceHandle === updated.sourceHandle,
      )
        ? current
        : {
            ...current,
            edges: current.edges.map((edge) =>
              edge.id === updated.id ? updated : edge,
            ),
          },
    );
  }

  function updateSelection(changes, setter) {
    const selections = changes.filter((item) => item.type === "select");
    if (!selections.length) return;
    setter((previous) => {
      const ids = new Set(previous);
      selections.forEach((item) =>
        item.selected ? ids.add(item.id) : ids.delete(item.id),
      );
      return [...ids];
    });
  }

  function moveNodes(changes) {
    updateSelection(changes, setSelected);
    const measured = changes.filter(
      (item) => item.type === "dimensions" && item.dimensions,
    );
    if (measured.length)
      setMeasurements((previous) => {
        const next = {};
        for (const node of graph.nodes) {
          if (previous[node.id]) next[node.id] = previous[node.id];
        }
        for (const item of measured) next[item.id] = item.dimensions;
        return next;
      });
    const positions = Object.fromEntries(
      changes
        .filter((item) => item.type === "position" && item.position)
        .map((item) => [item.id, item.position]),
    );
    if (Object.keys(positions).length)
      setMoving((previous) => ({ ...previous, ...positions }));
  }

  function finishDrag(event, node, dragNodes) {
    const positions = Object.fromEntries(
      (dragNodes?.length ? dragNodes : [node]).map((item) => [
        item.id,
        item.position,
      ]),
    );
    change((current) => ({
      ...current,
      nodes: current.nodes.map((item) =>
        positions[item.id] ? { ...item, position: positions[item.id] } : item,
      ),
    }));
    setMoving({});
  }

  return (
    <div className="workflow-editor">
      <header className="editor-heading">
        <Link to={workspacePath}>Back to workspace</Link>
        <h1>{flow.name}</h1>
        <small role="status">
          {invalid.length
            ? "Fix invalid parameters"
            : draft.saving
              ? "Saving…"
              : draft.dirty
                ? "Unsaved changes"
                : "Version " + draft.saved.number}
        </small>
        <button
          type="button"
          className="button"
          onClick={() => setModal("details")}
        >
          Details
        </button>
      </header>
      <div className="editor-toolbar">
        {manager && (
          <button
            className="button"
            type="button"
            onClick={() => setModal("automation")}
          >
            Automation
          </button>
        )}
        <button
          className="button"
          type="button"
          onClick={() => setModal("publication")}
        >
          Publication
        </button>
        <button
          className="button"
          type="button"
          onClick={() => setModal("credentials")}
        >
          Credentials
        </button>
        {editable &&
          selectedNode &&
          (selectedSpec?.credentials?.length > 0 ||
            [
              "http-request",
              "rest-api",
              "graphql",
              "rss",
              "local-storage",
              "file-upload",
              "file-download",
              "sqlite",
            ].includes(selectedNode.type)) && (
            <button
              className="button"
              type="button"
              onClick={() => setModal("node-credentials")}
            >
              Node credentials
            </button>
          )}
        {editable && (
          <>
            <button
              className="button"
              type="button"
              onClick={() => {
                setSource(null);
                setLibrary(!library);
              }}
            >
              <Plus size={15} /> Add node
            </button>
            <button
              className="button"
              type="button"
              aria-label="Undo"
              disabled={!draft.canUndo}
              onClick={() => historyAction("undo")}
            >
              <Undo2 size={16} />
            </button>
            <button
              className="button"
              type="button"
              aria-label="Redo"
              disabled={!draft.canRedo}
              onClick={() => historyAction("redo")}
            >
              <Redo2 size={16} />
            </button>
            <button
              className="button"
              type="button"
              aria-label="Duplicate selected nodes"
              disabled={!selected.length}
              onClick={duplicateNodes}
            >
              <Copy size={15} />
            </button>
            <button
              className="button"
              type="button"
              aria-label="Delete selection"
              disabled={!selected.length && !selectedEdges.length}
              onClick={removeSelected}
            >
              <Trash2 size={15} />
            </button>
            <button
              className="button"
              type="button"
              onClick={() => setModal("variables")}
            >
              Variables
            </button>
            <button
              className="button"
              type="button"
              onClick={() => setModal("templates")}
            >
              Templates
            </button>
            <button
              className="button"
              type="button"
              onClick={() => file.current.click()}
            >
              <Upload size={15} /> Import
            </button>
            <input
              type="file"
              ref={file}
              hidden
              accept=".json,application/json"
              onChange={importFile}
            />
            <button
              className="button"
              type="button"
              disabled={busy || !!invalid.length}
              onClick={async () => {
                const result = await request("POST", "/validate", graph);
                if (result) toast.success("Graph is valid");
              }}
            >
              Validate
            </button>
          </>
        )}
        <button
          className="button"
          type="button"
          onClick={() => exportGraph(flow.name, graph)}
        >
          <Download size={15} /> Export
        </button>
        <button
          className="button"
          type="button"
          onClick={() => {
            setPreview(null);
            setModal("versions");
          }}
        >
          <History size={15} /> Versions
        </button>
        <button
          className="button"
          type="button"
          onClick={() => setPanel(!panel)}
        >
          Executions
        </button>
        {editable && (
          <div className="editor-primary actions">
            <button
              className="button"
              type="button"
              disabled={draft.saving || !draft.dirty || !!invalid.length}
              onClick={draft.save}
            >
              <Save size={15} /> Save
            </button>
            <button
              className="button primary"
              type="button"
              disabled={
                busy || draft.saving || !!invalid.length || !sampleValid
              }
              onClick={runFlow}
            >
              <Play size={15} /> Run workflow
            </button>
          </div>
        )}
      </div>
      {draft.saveError && (
        <div className="editor-warning" role="alert">
          {draft.saveError}
          <button
            className="button"
            type="button"
            onClick={async () => {
              if (
                !window.confirm(
                  "Discard your local edits and reload the latest version?",
                )
              )
                return;
              try {
                draft.reset(await getPrivate(route + "/graph"));
                setInvalid([]);
              } catch (error) {
                toast.error(errorMessage(error));
              }
            }}
          >
            Reload latest
          </button>
        </div>
      )}
      <div className="editor-body">
        {library && editable && (
          <NodeLibrary
            specs={specs}
            onAdd={addNode}
            onClose={() => {
              setLibrary(false);
              setSource(null);
            }}
          />
        )}
        <div
          className="editor-canvas"
          aria-label="Workflow canvas"
          onDragOver={(event) => {
            if (editable) {
              event.preventDefault();
              event.dataTransfer.dropEffect = "copy";
            }
          }}
          onDrop={(event) => {
            event.preventDefault();
            const spec =
              specIndex[
                event.dataTransfer.getData("application/flowengine-node")
              ];
            if (spec)
              addNode(
                spec,
                canvas.screenToFlowPosition({
                  x: event.clientX,
                  y: event.clientY,
                }),
              );
          }}
        >
          <ReactFlow
            nodes={canvasNodes}
            edges={canvasEdges}
            nodeTypes={nodeTypes}
            defaultEdgeOptions={edgeDefaults}
            colorMode={theme}
            onNodesChange={moveNodes}
            onNodeDragStop={finishDrag}
            onEdgesChange={(changes) =>
              updateSelection(changes, setSelectedEdges)
            }
            onNodeClick={(_, node) => setInspectId(node.id)}
            onPaneClick={() => setInspectId(null)}
            onConnect={connect}
            onReconnect={reconnect}
            edgesReconnectable={editable}
            nodesDraggable={editable}
            nodesConnectable={editable}
            deleteKeyCode={null}
            fitView
            fitViewOptions={{ padding: 0.25 }}
            minZoom={0.2}
            maxZoom={2.5}
          >
            <Background variant={BackgroundVariant.Dots} gap={17} size={1.2} />
            <MiniMap
              pannable
              zoomable
              nodeColor={(node) =>
                node.data.status === "FAILED" ? "tomato" : "#7375ae"
              }
            />
            <Controls showInteractive={false} />
          </ReactFlow>
          {graph.nodes.length === 0 && (
            <div className="editor-empty">
              <p>
                {editable
                  ? "Drop a node here to start"
                  : "This version is empty."}
              </p>
              {editable && (
                <button
                  className="button"
                  type="button"
                  onClick={() => setLibrary(true)}
                >
                  Choose a node
                </button>
              )}
            </div>
          )}
        </div>
        {selectedNode && selectedSpec && (
          <NodeInspector
            key={selectedNode.id}
            node={selectedNode}
            spec={selectedSpec}
            editable={editable}
            update={updateNode}
            onTest={testNode}
            testing={busy}
            onValidity={validateField}
            onClose={() => setInspectId(null)}
          />
        )}
      </div>
      {panel && (
        <ExecutionPanel
          account={account}
          route={route}
          editable={editable}
          manager={manager}
          executionId={executionId}
          execution={run}
          selectExecution={(id) => {
            setExecutionId(id);
            setTestResult(null);
          }}
          selectNode={selectOne}
          selectedNode={inspectId}
          testResult={testResult}
          input={sample}
          setInput={setSample}
          trigger={trigger}
          setTrigger={setTrigger}
          mode={mode}
          setMode={setMode}
          triggerNode={triggerNode}
          setTriggerNode={setTriggerNode}
          triggerNodes={triggerNodes}
          sampleValid={sampleValid}
          setSampleValid={setSampleValid}
          onClose={() => setPanel(false)}
        />
      )}
      {modal === "publication" && (
        <Modal title="Workflow publication" onClose={() => setModal("")}>
          <Publication
            account={account}
            route={route}
            workspaceRoute={workspacePath}
            version={draft.saved.number}
            manager={manager}
            editable={editable}
            dirty={draft.dirty}
          />
        </Modal>
      )}
      {modal === "credentials" && (
        <Modal title="Workflow credentials" onClose={() => setModal("")}>
          <Credentials
            account={account}
            route={route}
            workspaceRoute={workspacePath}
            manager={manager}
            projectId={flow.project_id}
          />
        </Modal>
      )}
      {modal === "node-credentials" && selectedNode && (
        <Modal
          title="Node credentials and test response"
          onClose={() => setModal("")}
        >
          <NodeCredentials
            account={account}
            route={route}
            workspaceRoute={workspacePath}
            node={selectedNode}
            allowedKinds={selectedSpec?.credentials}
            update={updateNode}
            onClose={() => setModal("")}
          />
        </Modal>
      )}
      {modal === "variables" && (
        <Modal title="Workflow variables" onClose={() => setModal("")}>
          <JsonInput
            label="Variables object"
            value={graph.variables}
            onChange={(variables) => {
              if (
                variables &&
                typeof variables === "object" &&
                !Array.isArray(variables)
              )
                change((current) => ({ ...current, variables }));
              else toast.error("Variables must be a JSON object");
            }}
          />
          <small>Access values in expressions with vars["name"].</small>
        </Modal>
      )}
      {modal === "templates" && (
        <Modal title="Workflow templates" onClose={() => setModal("")}>
          {templates.isError && (
            <p role="alert" className="error">
              {errorMessage(templates.error)}
            </p>
          )}
          <ul className="editor-dialog-list">
            {templates.data?.map((entry) => (
              <li key={entry.label}>
                <button
                  className="button"
                  disabled={busy}
                  onClick={() => {
                    if (
                      !graph.nodes.length ||
                      window.confirm("Replace the canvas with this template?")
                    )
                      loadGraph(entry.graph).then(() => {
                        if (Object.hasOwn(entry, "sample"))
                          setSample(entry.sample);
                      });
                  }}
                >
                  {entry.label}
                </button>
                <p>{entry.description}</p>
              </li>
            ))}
          </ul>
        </Modal>
      )}
      {modal === "versions" && (
        <Modal title="Version history" onClose={() => setModal("")}>
          {versions.isError && (
            <p role="alert" className="error">
              {errorMessage(versions.error)}
            </p>
          )}
          <ul className="editor-dialog-list">
            {versions.data?.map((version) => (
              <li key={version.number}>
                <button
                  className="button"
                  onClick={() => previewVersion(version.number)}
                >
                  Version {version.number}
                </button>
                <small>{new Date(version.created_at).toLocaleString()}</small>
              </li>
            ))}
          </ul>
          {preview && (
            <>
              <DataView
                title={"Version " + preview.number}
                value={preview.graph}
              />
              {editable && (
                <button
                  className="button"
                  disabled={busy}
                  onClick={() => loadGraph(preview.graph)}
                >
                  Restore as new draft
                </button>
              )}
            </>
          )}
        </Modal>
      )}
      {modal === "details" && (
        <Modal title="Workflow details" onClose={() => setModal("")}>
          {editable ? (
            <form
              className="stack"
              onSubmit={(event) =>
                action.mutate(
                  {
                    method: "PATCH",
                    route,
                    data: values(event),
                  },
                  { onSuccess: () => setModal("") },
                )
              }
            >
              <Fields item={flow} />
              <button className="button primary" disabled={action.isPending}>
                Save details
              </button>
            </form>
          ) : (
            <p>{flow.description || flow.name}</p>
          )}
          {manager && (
            <button
              className="button"
              disabled={busy}
              onClick={async () => {
                const version = await draft.save();
                if (!version) return;
                const copy = await request("POST", "/duplicate", {
                  name: flow.name.slice(0, 91) + " copy",
                });
                if (copy) navigate(workspacePath + "/workflow/" + copy.id);
              }}
            >
              Duplicate workflow
            </button>
          )}
        </Modal>
      )}
      {modal === "automation" && manager && (
        <Modal title="Workflow automation" onClose={() => setModal("")}>
          <Automation account={account} route={route} nodes={triggerNodes} />
        </Modal>
      )}
      {draft.blocker.state === "blocked" && (
        <Modal title="Unsaved workflow changes" onClose={draft.blocker.reset}>
          <p>
            Leave this workflow and discard the changes still on this canvas?
          </p>
          <div className="actions">
            <button className="button" onClick={draft.blocker.reset}>
              Stay
            </button>
            <button className="button danger" onClick={draft.blocker.proceed}>
              Leave workflow
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

export default function WorkflowEditor(props) {
  return (
    <ReactFlowProvider>
      <CanvasEditor {...props} />
    </ReactFlowProvider>
  );
}
