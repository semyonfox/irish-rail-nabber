export interface BusServiceNotice {
  noticeId: string;
  header: string;
  description: string;
  url: string | null;
  category: string;
  /** match by route ID because operators can share a route number */
  routeIds: string[];
  routeShortNames: string[];
}

const categoryLabels: Record<string, string> = {
  disruption: "Disruption",
  diversion: "Diversion",
  delay: "Delays",
  stop_change: "Stop change",
  timetable: "Timetable",
  works: "Works",
};

export function noticeCategoryLabel(category: string) {
  return categoryLabels[category] ?? "Notice";
}
