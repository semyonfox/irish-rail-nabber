import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App.tsx";
import { telemetry } from "./utils/telemetry";
import { readTrips } from "./utils/savedTrips";

// only on entry, before the router starts handling links to the live map
if (location.pathname === "/" && !location.search && !location.hash && readTrips().length) {
  history.replaceState(history.state, "", "/trip");
}

telemetry.count("app_open");
createRoot(document.getElementById("root")!).render(<App />);
