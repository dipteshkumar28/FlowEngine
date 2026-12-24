import { useEffect, useRef, useState } from "react";
import Cropper from "react-easy-crop";

async function cropImage(source, area) {
  const image = new Image();
  image.src = source;
  await image.decode();
  const canvas = document.createElement("canvas");
  canvas.width = 256;
  canvas.height = 256;
  canvas
    .getContext("2d")
    .drawImage(image, area.x, area.y, area.width, area.height, 0, 0, 256, 256);
  return new Promise((resolve, reject) =>
    canvas.toBlob(
      (blob) =>
        blob ? resolve(blob) : reject(new Error("Unable to crop this image")),
      "image/png",
    ),
  );
}

export default function AvatarCrop({ source, onSave, onCancel }) {
  const dialog = useRef(null);
  const [position, setPosition] = useState({ x: 0, y: 0 });
  const [zoom, setZoom] = useState(1);
  const [area, setArea] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    dialog.current.showModal();
  }, []);

  async function save() {
    setBusy(true);
    try {
      await onSave(await cropImage(source, area));
    } catch {
      setError("Unable to save this image. Try a different file.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={dialog}
      className="dialog"
      aria-labelledby="crop-title"
      onCancel={onCancel}
    >
      <h2 id="crop-title">Crop avatar</h2>
      <div className="crop-stage">
        <Cropper
          image={source}
          crop={position}
          zoom={zoom}
          aspect={1}
          cropShape="round"
          onCropChange={setPosition}
          onZoomChange={setZoom}
          onCropComplete={(_, pixels) => setArea(pixels)}
        />
      </div>
      <label>
        Zoom{" "}
        <input
          type="range"
          min="1"
          max="3"
          step="0.05"
          value={zoom}
          onChange={(e) => setZoom(Number(e.target.value))}
        />
      </label>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div className="actions">
        <button
          type="button"
          className="button"
          onClick={onCancel}
          disabled={busy}
        >
          Cancel
        </button>
        <button
          type="button"
          className="button primary"
          onClick={save}
          disabled={!area || busy}
        >
          Save avatar
        </button>
      </div>
    </dialog>
  );
}
