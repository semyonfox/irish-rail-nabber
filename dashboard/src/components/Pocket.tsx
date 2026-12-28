import { useRef, useState, type PointerEvent, type ReactNode, type Ref } from "react";
import { Icon } from "./ui";
import "./pocket.css";

// how far a finger travels before a drag on the grip counts
const swipe = 48;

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
  const start = useRef<number | null>(null);
  const dragged = useRef(false);

  function endDrag(event: PointerEvent<HTMLButtonElement>) {
    if (start.current === null) return;
    const distance = event.clientY - start.current;
    start.current = null;
    dragged.current = Math.abs(distance) > 8;
    if (distance < -swipe) setTall(true);
    else if (distance > swipe && tall) setTall(false);
    else if (distance > swipe) onClose();
  }

  return (
    <section ref={ref} className="pocket" data-tall={tall} aria-label={label} tabIndex={-1}>
      <button
        type="button"
        className="pocket-grip"
        aria-expanded={tall}
        aria-label={tall ? "Show less" : "Show more"}
        onPointerDown={(event) => {
          start.current = event.clientY;
          dragged.current = false;
          event.currentTarget.setPointerCapture(event.pointerId);
        }}
        onPointerUp={endDrag}
        onPointerCancel={() => {
          start.current = null;
        }}
        onClick={() => {
          if (!dragged.current) setTall(!tall);
          dragged.current = false;
        }}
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
