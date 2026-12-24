import { Compass, Flame, Leaf, Moon, Sun } from "lucide-react";
import { useEffect, useState } from "react";
import { getPrivate } from "../services/api";

export const presets = {
  ember: { icon: Flame, color: "#ffe2db", ink: "#912f21" },
  ocean: { icon: Compass, color: "#d6e8fd", ink: "#234c88" },
  forest: { icon: Leaf, color: "#d8eedf", ink: "#205e3b" },
  violet: { icon: Moon, color: "#e9dffd", ink: "#553394" },
  sun: { icon: Sun, color: "#ffedc5", ink: "#754414" },
};

export function defaultAvatar(name, id) {
  const initial =
    Array.from((name || "").trim())[0]?.toLocaleUpperCase() || "?";
  const colors = Object.values(presets);
  const hash = Array.from(id || name || "").reduce(
    (value, char) => value + char.codePointAt(0),
    0,
  );
  return { initial, ...colors[hash % colors.length] };
}

export default function Avatar({ account, size = 36 }) {
  const [preview, setPreview] = useState(null);
  const version = account.avatar_version;
  useEffect(() => {
    if (!version) return;
    let active = true;
    let url;
    getPrivate("/profile/avatar/image", { responseType: "blob" })
      .then((blob) => {
        if (!active) return;
        url = URL.createObjectURL(blob);
        setPreview({ version, url });
      })
      .catch(() => {});
    return () => {
      active = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [version]);

  const preset = presets[account.avatar_preset];
  const fallback = defaultAvatar(account.name, account.id);
  const { color, ink } = preset || fallback;
  const Icon = preset?.icon;
  return (
    <span
      className="avatar"
      style={{
        width: size,
        height: size,
        background: color,
        color: ink,
        fontSize: size / 2.5,
      }}
    >
      {version && preview?.version === version ? (
        <img src={preview.url} alt="" />
      ) : Icon ? (
        <Icon size={size / 2} aria-hidden="true" />
      ) : (
        fallback.initial
      )}
    </span>
  );
}
