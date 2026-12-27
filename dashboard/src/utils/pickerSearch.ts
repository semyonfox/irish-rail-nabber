export interface PickerOption {
  value: string;
  label: string;
  meta?: string;
  group?: string;
  detail?: string;
}

function plain(text: string) {
  return text
    .toLowerCase()
    .normalize("NFD")
    .replace(/\p{M}|['’]/gu, "")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

function prefixDistance(typed: string, word: string) {
  let beforeLast: number[] = [];
  let last = Array.from({ length: word.length + 1 }, (_, index) => index);
  for (let row = 1; row <= typed.length; row++) {
    const current = [row];
    for (let column = 1; column <= word.length; column++) {
      const changed = typed[row - 1] === word[column - 1] ? 0 : 1;
      let cost = Math.min(last[column] + 1, current[column - 1] + 1, last[column - 1] + changed);
      if (
        row > 1 &&
        column > 1 &&
        typed[row - 1] === word[column - 2] &&
        typed[row - 2] === word[column - 1]
      )
        cost = Math.min(cost, beforeLast[column - 2] + 1);
      current.push(cost);
    }
    beforeLast = last;
    last = current;
  }
  return Math.min(...last);
}

function allowedTypos(typed: string) {
  if (typed.length < 4 || /\p{N}/u.test(typed)) return 0;
  return typed.length < 8 ? 1 : 2;
}

function exactRank(query: string, label: string, meta: string) {
  if (meta === query) return 0;
  if (label.startsWith(query)) return 1;
  const words = `${label} ${meta}`.split(" ");
  const typed = query.split(" ");
  if (typed.every((part) => words.some((word) => word.startsWith(part)))) return 2;
  return `${label} ${meta}`.includes(query) ? 3 : undefined;
}

function typoRank(query: string, label: string) {
  const words = label.split(" ");
  let total = 0;
  for (const typed of query.split(" ")) {
    const limit = allowedTypos(typed);
    if (words.some((word) => word.startsWith(typed))) continue;
    if (limit === 0) return undefined;
    let distance = limit + 1;
    for (const word of words) {
      if (word.length + limit < typed.length) continue;
      // longer prefixes already need more insertions than the typo limit
      distance = Math.min(distance, prefixDistance(typed, word.slice(0, typed.length + limit)));
      if (distance === 1) break;
    }
    if (distance > limit) return undefined;
    total += distance;
  }
  return total;
}

function regroup(options: PickerOption[]) {
  const groups = new Map<string | undefined, PickerOption[]>();
  for (const option of options)
    groups.set(option.group, [...(groups.get(option.group) ?? []), option]);
  return [...groups.values()].flat();
}

export function searchOptions(
  options: PickerOption[],
  search: string,
  grouped = false,
): PickerOption[] {
  const query = plain(search);
  if (!query) return options;
  const entries = options.map((option) => ({
    option,
    label: plain(grouped ? `${option.group} ${option.label}` : option.label),
    meta: plain(option.detail ?? option.meta ?? ""),
  }));
  const ranked = (rank: (entry: (typeof entries)[number]) => number | undefined) =>
    entries
      .flatMap((entry) => {
        const score = rank(entry);
        return score === undefined ? [] : [{ option: entry.option, score }];
      })
      .sort((left, right) => left.score - right.score)
      .map(({ option }) => option);
  const exact = ranked(({ label, meta }) => exactRank(query, label, meta));
  const found = exact.length > 0 ? exact : ranked(({ label }) => typoRank(query, label));
  return grouped ? regroup(found) : found;
}
