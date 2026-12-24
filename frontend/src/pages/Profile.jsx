import { useEffect, useState } from "react";
import toast from "react-hot-toast";
import Avatar, { presets } from "../components/Avatar";
import AvatarCrop from "../components/AvatarCrop";
import { errorMessage, write } from "../services/api";

const privateRequest = { private: true };

export default function Profile({ account, onAccount }) {
  const [name, setName] = useState(account.name);
  const [source, setSource] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(
    () => () => {
      if (source) URL.revokeObjectURL(source);
    },
    [source],
  );

  async function update(method, path, data, options = privateRequest) {
    setBusy(true);
    try {
      onAccount(await write(method, path, data, options));
      toast.success("Profile updated");
      return true;
    } catch (error) {
      toast.error(errorMessage(error));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function chooseFile(event) {
    const file = event.target.files[0];
    event.target.value = "";
    if (!file) return;
    if (
      file.size > 12 * 1024 * 1024 ||
      !["image/png", "image/jpeg", "image/webp"].includes(file.type)
    ) {
      toast.error("Choose a PNG, JPEG, or WebP image up to 12 MB.");
      return;
    }
    const url = URL.createObjectURL(file);
    const image = new Image();
    image.src = url;
    try {
      await image.decode();
      setSource(url);
    } catch {
      URL.revokeObjectURL(url);
      toast.error("Unable to open this image.");
    }
  }

  return (
    <>
      <h1>Profile</h1>
      <p className="intro">Manage your name and profile picture.</p>
      <section className="panel">
        <h2>Personal information</h2>
        <form
          className="stack form-width"
          onSubmit={(event) => {
            event.preventDefault();
            update("PATCH", "/profile", { name });
          }}
        >
          <label>
            Name
            <input
              placeholder="Enter your display name"
              required
              value={name}
              maxLength={100}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <label>
            Email
            <input type="email" readOnly value={account.email} />
          </label>
          <div>
            <button className="button primary" disabled={busy}>
              Save profile
            </button>
          </div>
        </form>
      </section>
      <section className="panel">
        <h2>Profile picture</h2>
        <div className="avatar-options">
          <Avatar account={account} size={72} />
          <div className="stack">
            <label className="upload-label">
              Upload from this device
              <input
                type="file"
                accept="image/png,image/jpeg,image/webp"
                disabled={busy}
                onChange={chooseFile}
              />
            </label>
            <button
              className="button"
              type="button"
              disabled={
                busy || (!account.avatar_version && !account.avatar_preset)
              }
              onClick={() =>
                update("PUT", "/profile/avatar/preset", { preset: null })
              }
            >
              Remove picture and reset to initial
            </button>
          </div>
        </div>
        <div className="presets" aria-label="Preset avatars">
          {Object.entries(presets).map(([name, { icon: Icon, color, ink }]) => (
            <button
              key={name}
              type="button"
              aria-label={name[0].toUpperCase() + name.slice(1)}
              aria-pressed={account.avatar_preset === name}
              style={{ background: color, color: ink }}
              disabled={busy}
              onClick={() =>
                update("PUT", "/profile/avatar/preset", { preset: name })
              }
            >
              <Icon size={19} />
            </button>
          ))}
        </div>
      </section>
      {source && (
        <AvatarCrop
          source={source}
          onCancel={() => setSource(null)}
          onSave={async (blob) => {
            const saved = await update("PUT", "/profile/avatar/image", blob, {
              private: true,
              headers: { "Content-Type": blob.type },
            });
            if (saved) setSource(null);
            else throw new Error("Avatar upload failed");
          }}
        />
      )}
    </>
  );
}
