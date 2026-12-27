import { useState, useSyncExternalStore, type ReactNode } from "react";
import "./splitPage.css";

const wide = window.matchMedia("(min-width: 901px)");

function subscribe(onChange: () => void) {
  wide.addEventListener("change", onChange);
  return () => wide.removeEventListener("change", onChange);
}

export default function SplitPage({
  children,
  map,
  bus = false,
  mapOpen = false,
}: {
  children: ReactNode;
  map?: ReactNode;
  bus?: boolean;
  mapOpen?: boolean;
}) {
  const isWide = useSyncExternalStore(subscribe, () => wide.matches);
  const [shown, setShown] = useState(mapOpen);
  return (
    <div className={bus ? "split-page bus-page" : "split-page"}>
      <div className="split-list">
        {children}
        {map && !isWide ? (
          <button
            type="button"
            className="btn btn-quiet split-toggle"
            aria-expanded={shown}
            onClick={() => setShown(!shown)}
          >
            {shown ? "Hide map" : "Show map"}
          </button>
        ) : null}
      </div>
      {isWide || (map && shown) ? <div className="split-map">{map}</div> : null}
    </div>
  );
}
