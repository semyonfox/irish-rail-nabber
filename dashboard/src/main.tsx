import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App.tsx";
import { telemetry } from "./utils/telemetry";
import { readTrips } from "./utils/savedTrips";

const openedAtRoot = location.pathname === "/" && !location.search && !location.hash;
if (openedAtRoot && readTrips().length) {
  history.replaceState(history.state, "", "/trip");
}

telemetry.count("app_open");
createRoot(document.getElementById("root")!).render(<App />);
