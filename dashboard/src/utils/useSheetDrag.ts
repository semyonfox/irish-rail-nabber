import { useRef, type MouseEvent, type PointerEvent } from "react";

// px before a touch counts as a drag, and px per ms for a flick
const slop = 8;
const flick = 0.5;
const step = 48;

interface Drag {
  id: number;
  x: number;
  y: number;
  dy: number;
  moving: boolean;
  speed: number;
  last: { y: number; at: number };
}

/** lets a finger on the top bar pull a panel down to close it. spread the result on the panel */
export function useSheetDrag({
  bar,
  onClose,
  tall = false,
  onTall,
}: {
  bar: string;
  onClose: () => void;
  tall?: boolean;
  onTall?: (tall: boolean) => void;
}) {
  const drag = useRef<Drag | null>(null);
  const dragged = useRef(false);

  function slide(panel: HTMLElement, from: number, to: number) {
    panel.style.translate = to ? `0 ${to}px` : "";
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return Promise.resolve();
    return panel.animate([{ translate: `0 ${from}px` }, { translate: `0 ${to}px` }], {
      duration: 180,
      easing: "ease-out",
    }).finished;
  }

  function end(event: PointerEvent<HTMLElement>) {
    const current = drag.current;
    if (current?.id !== event.pointerId) return;
    drag.current = null;
    if (!current.moving) return;
    setTimeout(() => {
      dragged.current = false;
    });
    const panel = event.currentTarget;
    const { dy } = current;
    const cancelled = event.type === "pointercancel";
    const speed = event.timeStamp - current.last.at < 100 ? current.speed : 0;
    const { top, height } = panel.getBoundingClientRect();
    if (!cancelled && (speed > flick || dy > height * (tall ? 0.5 : 0.33))) {
      void slide(panel, dy, dy + window.innerHeight - top).then(() => {
        if (panel.isConnected) onClose();
      });
      return;
    }
    if (!cancelled && tall && dy > step) {
      panel.style.translate = "";
      onTall?.(false);
      return;
    }
    if (!cancelled && (dy < -step || speed < -flick)) onTall?.(true);
    void slide(panel, Math.max(0, dy), 0);
  }

  return {
    onPointerDown(event: PointerEvent<HTMLElement>) {
      const target = event.target;
      if (!event.isPrimary || event.button || !(target instanceof Element)) return;
      if (!target.closest(bar)) return;
      dragged.current = false;
      const { pointerId: id, clientX: x, clientY: y, timeStamp: at } = event;
      drag.current = { id, x, y, dy: 0, moving: false, speed: 0, last: { y, at } };
    },
    onPointerMove(event: PointerEvent<HTMLElement>) {
      const current = drag.current;
      if (current?.id !== event.pointerId) return;
      const dy = event.clientY - current.y;
      if (!current.moving) {
        if (Math.abs(dy) < slop) return;
        if (Math.abs(dy) < Math.abs(event.clientX - current.x)) {
          drag.current = null;
          return;
        }
        current.moving = true;
        dragged.current = true;
        event.currentTarget.setPointerCapture(event.pointerId);
      }
      const elapsed = event.timeStamp - current.last.at;
      if (elapsed > 0) {
        current.speed = (event.clientY - current.last.y) / elapsed;
        current.last = { y: event.clientY, at: event.timeStamp };
      }
      current.dy = dy;
      event.currentTarget.style.translate = `0 ${Math.max(0, dy)}px`;
    },
    onPointerUp: end,
    onPointerCancel: end,
    // letting go over a button isn't a press
    onClickCapture(event: MouseEvent<HTMLElement>) {
      if (!dragged.current) return;
      event.preventDefault();
      event.stopPropagation();
    },
  };
}
