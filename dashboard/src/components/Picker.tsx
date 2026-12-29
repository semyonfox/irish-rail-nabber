import {
  Fragment,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { useSheetDrag } from "../utils/useSheetDrag";
import { searchOptions, type PickerOption } from "../utils/pickerSearch";
import { Icon } from "./ui";
import "./picker.css";

interface PickerProps {
  label: string;
  value: string;
  options: PickerOption[] | undefined;
  onChange: (option: PickerOption) => void;
  placeholder: string;
  emptyText: string;
  className?: string;
  id?: string;
  children?: ReactNode;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  onSearch?: (search: string) => void;
  problem?: ReactNode;
  grouped?: boolean;
  ordered?: boolean;
}

const gap = 6;
const edge = 12;

function place(panel: HTMLElement, trigger: HTMLElement) {
  const viewport = window.visualViewport;
  const top = viewport?.offsetTop ?? 0;
  const height = viewport?.height ?? window.innerHeight;
  if (window.matchMedia("(max-width: 639px)").matches) {
    panel.dataset.side = "sheet";
    panel.style.cssText = `top:${top + 8}px;max-height:${height - 16}px;translate:${panel.style.translate}`;
    return;
  }
  const anchor = trigger.getBoundingClientRect();
  const below = top + height - anchor.bottom - gap - edge;
  const above = anchor.top - top - gap - edge;
  const wanted = 380;
  const up = below < wanted && above > below;
  const width = Math.min(Math.max(anchor.width, 320), window.innerWidth - edge * 2);
  const left = Math.max(edge, Math.min(anchor.left, window.innerWidth - width - edge));
  panel.dataset.side = up ? "above" : "below";
  panel.style.cssText = [
    `left:${left}px`,
    `width:${width}px`,
    `max-height:${Math.min(wanted, up ? above : below)}px`,
    up ? `bottom:${window.innerHeight - anchor.top + gap}px` : `top:${anchor.bottom + gap}px`,
  ].join(";");
}

function PickerPanel({
  label,
  value,
  options,
  placeholder,
  emptyText,
  onSearch,
  problem,
  grouped,
  ordered,
  initialSearch,
  trigger,
  choose,
  close,
}: Pick<
  PickerProps,
  | "label"
  | "value"
  | "options"
  | "placeholder"
  | "emptyText"
  | "onSearch"
  | "problem"
  | "grouped"
  | "ordered"
> & {
  initialSearch: string;
  trigger: HTMLElement;
  choose: (option: PickerOption) => void;
  close: (refocus: boolean) => void;
}) {
  const listId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef(close);
  const drag = useSheetDrag({
    bar: '[data-side="sheet"] .picker-search',
    onClose: () => close(true),
  });
  const [search, setSearch] = useState(initialSearch);
  const [moved, setMoved] = useState<string>();
  const results = options && (onSearch ? options : searchOptions(options, search, grouped));
  const fallback = search ? undefined : results?.find((option) => option.value === value);
  const active = results?.find((option) => option.value === moved) ?? fallback ?? results?.[0];
  const activeIndex = active && results ? results.indexOf(active) : -1;

  useLayoutEffect(() => {
    closeRef.current = close;
  }, [close]);

  useLayoutEffect(() => {
    const panel = panelRef.current;
    if (!panel) return;
    const update = () => place(panel, trigger);
    update();
    inputRef.current?.focus({ preventScroll: true });
    listRef.current
      ?.querySelector('[data-active="true"]')
      ?.scrollIntoView({ block: "center", inline: "nearest" });
    const outside = (event: PointerEvent) => {
      const target = event.target;
      if (target instanceof Node && !panel.contains(target) && !trigger.contains(target))
        closeRef.current(false);
    };
    window.addEventListener("resize", update);
    window.addEventListener("scroll", update, true);
    window.visualViewport?.addEventListener("resize", update);
    window.visualViewport?.addEventListener("scroll", update);
    document.addEventListener("pointerdown", outside);
    return () => {
      window.removeEventListener("resize", update);
      window.removeEventListener("scroll", update, true);
      window.visualViewport?.removeEventListener("resize", update);
      window.visualViewport?.removeEventListener("scroll", update);
      document.removeEventListener("pointerdown", outside);
    };
  }, [trigger]);

  function move(index: number) {
    if (!results?.length) return;
    const next = Math.max(0, Math.min(results.length - 1, index));
    setMoved(results[next].value);
    const rows = listRef.current?.querySelectorAll('[role="option"]');
    rows?.[next]?.scrollIntoView({ block: "nearest" });
  }

  function onKeyDown(event: KeyboardEvent) {
    event.stopPropagation();
    if (event.nativeEvent.isComposing) return;
    if (event.key === "Tab") {
      close(true);
      return;
    }
    const steps: Record<string, () => void> = {
      ArrowDown: () => move(activeIndex + 1),
      ArrowUp: () => move(activeIndex - 1),
      Home: () => move(0),
      End: () => move((results?.length ?? 0) - 1),
      Escape: () => close(true),
      Enter: () => {
        if (active) choose(active);
      },
    };
    const step = event.shiftKey ? undefined : steps[event.key];
    if (!step) return;
    event.preventDefault();
    step();
  }

  const count = results?.length ?? 0;
  const status = problem
    ? ""
    : !results
      ? "Searching"
      : count === 0
        ? emptyText
        : `${count} ${count === 1 ? "result" : "results"}`;

  return createPortal(
    <>
      <div className="picker-backdrop" />
      <div
        ref={panelRef}
        className="picker-panel"
        role="dialog"
        aria-label={label}
        onKeyDown={onKeyDown}
        {...drag}
      >
        <div className="picker-search">
          <Icon name="search" />
          <input
            ref={inputRef}
            type="text"
            role="combobox"
            aria-label={label}
            aria-expanded="true"
            aria-autocomplete="list"
            aria-controls={listId}
            aria-activedescendant={activeIndex < 0 ? undefined : `${listId}-${activeIndex}`}
            autoComplete="off"
            autoCorrect="off"
            spellCheck={false}
            enterKeyHint="done"
            placeholder={placeholder}
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setMoved(undefined);
              onSearch?.(event.target.value);
              listRef.current?.scrollTo({ top: 0 });
            }}
          />
          <button
            type="button"
            className="icon-btn picker-close"
            aria-label="Close"
            tabIndex={-1}
            onClick={() => close(true)}
          >
            <Icon name="x" />
          </button>
        </div>
        <p className="sr-only" role="status">
          {status}
        </p>
        {problem ??
          (count === 0 ? (
            <p className="picker-empty">{results ? emptyText : "Searching…"}</p>
          ) : null)}
        <div
          ref={listRef}
          id={listId}
          className="picker-list"
          role="listbox"
          aria-label={label}
          hidden={Boolean(problem) || count === 0}
          onMouseDown={(event) => event.preventDefault()}
        >
          {results?.map((option, index) => (
            <Fragment key={option.value}>
              {(grouped || ordered || !search) &&
              option.group &&
              option.group !== results[index - 1]?.group ? (
                <div className="picker-group" role="presentation">
                  {option.group}
                </div>
              ) : null}
              <div
                id={`${listId}-${index}`}
                role="option"
                className="picker-option"
                aria-selected={option.value === value}
                aria-label={
                  grouped
                    ? [option.group, option.label, option.meta, option.detail]
                        .filter(Boolean)
                        .join(", ")
                    : undefined
                }
                data-active={index === activeIndex}
                onPointerMove={() => {
                  if (index !== activeIndex) setMoved(option.value);
                }}
                onClick={() => choose(option)}
              >
                <span className="picker-label">
                  {option.label}
                  {option.detail ? <small>{option.detail}</small> : null}
                </span>
                {option.meta ? <span className="picker-meta">{option.meta}</span> : null}
                {option.value === value ? <Icon name="check" /> : null}
              </div>
            </Fragment>
          ))}
        </div>
      </div>
    </>,
    document.body,
  );
}

export default function Picker({
  id,
  className = "control picker-trigger",
  children,
  open,
  onOpenChange,
  onChange,
  ...panel
}: PickerProps) {
  const [trigger, setTrigger] = useState<HTMLButtonElement | null>(null);
  const [ownOpen, setOwnOpen] = useState(false);
  const [initialSearch, setInitialSearch] = useState("");
  const isOpen = open ?? ownOpen;

  function setOpen(next: boolean, search = "") {
    setInitialSearch(search);
    panel.onSearch?.(search);
    setOwnOpen(next);
    onOpenChange?.(next);
  }

  function close(refocus: boolean) {
    if (refocus) trigger?.focus({ preventScroll: true });
    setOpen(false);
  }

  const selected = panel.options?.find((option) => option.value === panel.value);
  const chosen =
    panel.grouped && selected ? `${selected.group}, ${selected.label}` : selected?.label;
  return (
    <>
      <button
        ref={setTrigger}
        id={id}
        type="button"
        className={className}
        aria-haspopup="dialog"
        aria-expanded={isOpen}
        aria-label={children ? undefined : `${panel.label}: ${chosen ?? "none chosen"}`}
        onClick={() => setOpen(!isOpen)}
        onKeyDown={(event) => {
          const typed = event.key.length === 1 && event.key !== " ";
          if (event.ctrlKey || event.metaKey || event.altKey) return;
          if (!typed && event.key !== "ArrowDown") return;
          event.preventDefault();
          setOpen(true, typed ? event.key : "");
        }}
      >
        {children ?? (
          <>
            <span className="picker-value">{chosen ?? panel.placeholder}</span>
            <Icon name="sortDown" />
          </>
        )}
      </button>
      {isOpen && trigger ? (
        <PickerPanel
          {...panel}
          initialSearch={initialSearch}
          trigger={trigger}
          close={close}
          choose={(option) => {
            close(true);
            onChange(option);
          }}
        />
      ) : null}
    </>
  );
}
