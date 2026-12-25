import { BUS_LIVE_CONDITIONS } from "../graphql/queries";
import {
  noticeCategoryLabel,
  noticesForRoute,
  type BusServiceNotice,
} from "../utils/busConditions";
import { usePollingQuery } from "../utils/usePollingQuery";
import { Card } from "./ui";

export default function BusNotices({ routeIds }: { routeIds: (string | null)[] }) {
  const [{ data }] = usePollingQuery<{ busServiceNotices: BusServiceNotice[] }>({
    query: BUS_LIVE_CONDITIONS,
    pollInterval: 60_000,
  });
  const notices = new Set(
    routeIds.flatMap((routeId) => noticesForRoute(data?.busServiceNotices ?? [], routeId)),
  );
  if (notices.size === 0) return null;
  return (
    <Card title="Service notices">
      {[...notices].map((notice) => (
        <details key={notice.noticeId} className="notice-row">
          <summary>
            <small>
              {noticeCategoryLabel(notice.category)} · {notice.routeShortNames.join(", ")}
            </small>
            <strong>{notice.header}</strong>
          </summary>
          <p>{notice.description}</p>
          {notice.url ? (
            <a href={notice.url} target="_blank" rel="noreferrer">
              Read the full notice
            </a>
          ) : null}
        </details>
      ))}
    </Card>
  );
}
