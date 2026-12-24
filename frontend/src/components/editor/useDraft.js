import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { useBlocker } from "react-router-dom";
import { errorMessage, write } from "../../services/api";

export function historyReducer(state, action) {
  if (action.type === "reset")
    return { current: action.graph, before: [], after: [] };
  if (action.type === "undo" && state.before.length) {
    return {
      current: state.before.at(-1),
      before: state.before.slice(0, -1),
      after: [state.current, ...state.after],
    };
  }
  if (action.type === "redo" && state.after.length) {
    return {
      current: state.after[0],
      before: [...state.before, state.current],
      after: state.after.slice(1),
    };
  }
  if (action.type === "change") {
    const next = action.update(state.current);
    if (next !== state.current)
      return {
        current: next,
        before: [...state.before.slice(-49), state.current],
        after: [],
      };
  }
  return state;
}

export function useDraft(initial, route, editable, invalid) {
  const [history, dispatch] = useReducer(historyReducer, {
    current: initial.graph,
    before: [],
    after: [],
  });
  const [saved, setSaved] = useState(initial);
  const [saving, setSaving] = useState(false);
  const [saveError, setError] = useState("");
  const inFlight = useRef(null);
  const current = history.current;
  const dirty = JSON.stringify(current) !== JSON.stringify(saved.graph);
  const blocker = useBlocker(editable && (dirty || invalid));

  const change = useCallback((update) => {
    setError("");
    dispatch({ type: "change", update });
  }, []);
  const moveHistory = useCallback((type) => {
    setError("");
    dispatch({ type });
  }, []);

  const save = useCallback(async () => {
    if (!editable || !dirty || invalid) return invalid ? null : saved;
    if (inFlight.current) return inFlight.current;
    setSaving(true);
    setError("");
    const task = write(
      "POST",
      route + "/versions",
      { base_version: saved.number, graph: current },
      { private: true },
    )
      .then((version) => {
        setSaved({ ...version, graph: current });
        return version;
      })
      .catch((error) => {
        setError(errorMessage(error));
        return null;
      })
      .finally(() => {
        inFlight.current = null;
        setSaving(false);
      });
    inFlight.current = task;
    return task;
  }, [current, dirty, editable, invalid, route, saved]);

  useEffect(() => {
    if (!editable || !dirty || invalid || saving || saveError) return;
    const timeout = window.setTimeout(save, 1100);
    return () => window.clearTimeout(timeout);
  }, [dirty, editable, invalid, save, saveError, saving]);

  useEffect(() => {
    if (!editable || (!dirty && !invalid)) return;
    const warn = (event) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty, editable, invalid]);

  function reset(version) {
    dispatch({ type: "reset", graph: version.graph });
    setSaved(version);
    setError("");
  }

  return {
    graph: current,
    reset,
    change,
    dirty,
    save,
    saving,
    saveError,
    saved,
    moveHistory,
    blocker,
    canUndo: history.before.length > 0,
    canRedo: history.after.length > 0,
  };
}
