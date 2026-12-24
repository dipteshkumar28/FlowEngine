import { useEffect, useState } from "react";

const KEY = "flowengine-theme";

export function readTheme() {
  const saved = localStorage.getItem(KEY);
  return ["light", "dark", "system"].includes(saved) ? saved : "system";
}

export function applyTheme(
  theme,
  media = window.matchMedia("(prefers-color-scheme: dark)"),
) {
  const dark = theme === "dark" || (theme === "system" && media.matches);
  document.documentElement.classList.toggle("dark", dark);
  document.documentElement.style.colorScheme = dark ? "dark" : "light";
}

export function useTheme(account) {
  const [local, setLocal] = useState(readTheme);
  const theme = account?.theme && account.theme !== "system" ? account.theme : local;
  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const update = () => applyTheme(theme, media);
    localStorage.setItem(KEY, theme);
    setLocal(theme);
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, [theme]);
  return [theme, setLocal];
}
