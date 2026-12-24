import { useEffect, useId, useRef } from "react";

export function Modal({ title, onClose, children }) {
  const dialog = useRef(null);
  const titleId = useId();
  useEffect(() => {
    dialog.current.showModal();
  }, []);
  return (
    <dialog
      ref={dialog}
      className="dialog tenant-dialog"
      aria-labelledby={titleId}
      onCancel={onClose}
    >
      <div className="section-heading">
        <h2 id={titleId}>{title}</h2>
        <button type="button" className="button" onClick={onClose}>
          Close
        </button>
      </div>
      {children}
    </dialog>
  );
}

export function Fields({ item }) {
  return (
    <>
      <label>
        Name
        <input placeholder="Enter a name" name="name" required maxLength={100} defaultValue={item?.name} />
      </label>
      <label>
        Description
        <textarea
          placeholder="Add a short description (optional)"
          name="description"
          maxLength={500}
          rows={3}
          defaultValue={item?.description}
        />
      </label>
    </>
  );
}

export function values(event) {
  event.preventDefault();
  return Object.fromEntries(new FormData(event.currentTarget));
}

export function RoleOptions({ admin = false, restricted = false }) {
  return (
    <>
      {restricted && <option value="">Restricted</option>}
      <option value="VIEWER">Viewer</option>
      <option value="EDITOR">Editor</option>
      {admin && <option value="ADMIN">Admin</option>}
    </>
  );
}

export function ConfirmDelete({ name, pending, onDelete }) {
  return (
    <form
      className="stack"
      onSubmit={(event) => {
        const data = values(event);
        if (data.confirmation === name) onDelete();
        else
          event.currentTarget.elements.confirmation.setCustomValidity(
            "Enter the exact name.",
          );
      }}
    >
      <label>
        Type {name} to confirm
        <input
          placeholder={name}
          name="confirmation"
          required
          onChange={(event) => event.target.setCustomValidity("")}
        />
      </label>
      <button className="button danger" disabled={pending}>
        Delete {name}
      </button>
    </form>
  );
}
