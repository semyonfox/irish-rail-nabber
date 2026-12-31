import { useState, type ReactNode, type Ref } from "react";
import { useSheetDrag } from "../utils/useSheetDrag";
import { Icon } from "./ui";
import "./pocket.css";

/** the details beside the map, as a sheet along the bottom on phones */
export default function Pocket({
  ref,
  label,
  onClose,
  children,
}: {
  ref: Ref<HTMLElement>;
  label: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const [tall, setTall] = useState(false);
  const drag = useSheetDrag({
    bar: ".pocket-grip, .pocket-close, .pocket-body > header:first-child",
    onClose,
    tall,
    onTall: setTall,
  });

  return (
    <section
      ref={ref}
      className="pocket"
      data-tall={tall}
      aria-label={label}
      tabIndex={-1}
      {...drag}
    >
      <button
        type="button"
        className="pocket-grip"
        aria-expanded={tall}
        aria-label={tall ? "Show less" : "Show more"}
        onClick={() => setTall(!tall)}
      />
      <button
        type="button"
        className="icon-btn pocket-close"
        aria-label={`Close ${label.toLowerCase()}`}
        onClick={onClose}
      >
        <Icon name="x" />
      </button>
      <div className="pocket-body">{children}</div>
    </section>
  );
}
