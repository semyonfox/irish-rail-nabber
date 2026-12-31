import { BUS_SERVICE_NOTICES } from "../graphql/queries";
import { noticeCategoryLabel, type BusServiceNotice } from "../utils/busConditions";
import { usePollingQuery } from "../utils/usePollingQuery";
import { Card } from "./ui";

export default function BusNotices({ routeId }: { routeId: string | null }) {
  const [{ data }] = usePollingQuery<{ busServiceNotices: BusServiceNotice[] }>({
    query: BUS_SERVICE_NOTICES,
    pollInterval: 60_000,
  });
  if (!routeId) return null;
  const notices = (data?.busServiceNotices ?? []).filter((notice) =>
    notice.routeIds.includes(routeId),
  );
  if (!notices.length) return null;
  return (
    <Card title="Service notices">
      {notices.map((notice) => (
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
