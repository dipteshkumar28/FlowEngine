import React from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, RouterProvider } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Toaster } from "react-hot-toast";
import App from "./App";
import { applyTheme, readTheme } from "./context/Theme";
import "./index.css";

applyTheme(readTheme());

const client = new QueryClient({
  defaultOptions: { queries: { retry: false } },
});
const router = createBrowserRouter([{ path: "*", element: <App /> }]);
createRoot(document.getElementById("root")).render(
  <QueryClientProvider client={client}>
    <RouterProvider router={router} />
    <Toaster position="bottom-right" />
  </QueryClientProvider>,
);
