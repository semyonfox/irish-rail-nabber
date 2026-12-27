import { lazy, Suspense, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "../auth/useAuth";
import BusAttribution from "../components/BusAttribution";
import { Card, Empty, Icon, PageHeader, Segmented } from "../components/ui";
import { stopPath, type Mode } from "../utils/paths";
import "./data.css";

const BusHistoryPanel = lazy(() => import("../components/BusHistoryPanel"));
const BusRouteRankings = lazy(() => import("../components/BusRouteRankings"));
const BusStopRankings = lazy(() => import("../components/BusStopRankings"));
const BusPublished = lazy(() => import("../components/BusPublished"));
const CountryBoard = lazy(() => import("../components/CountryBoard"));
const Insights = lazy(() => import("./Insights"));
const RailHistory = lazy(() => import("../components/RailHistory"));
const RailRouteRankings = lazy(() => import("../components/RailRouteRankings"));
const StationTable = lazy(() => import("../components/StationTable"));

const compareOptions = {
  bus: [
    { value: "routes", label: "Routes" },
    { value: "stops", label: "Stops" },
  ],
  rail: [
    { value: "routes", label: "Lines" },
    { value: "stops", label: "Stations" },
    { value: "now", label: "Trains now" },
  ],
};

export default function Data() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const { user, loading } = useAuth();
  const admin = user?.role === "admin";
  const paid = admin || user?.role === "coffee" || user?.role === "pro";
  const mode: Mode = params.get("mode") === "rail" ? "rail" : "bus";
  const asked = params.get("view");
  const view =
    asked === "compare" || (asked === "nta" && mode === "bus") || (asked === "notices" && admin)
      ? asked
      : "overview";
  const by =
    compareOptions[mode].find((option) => option.value === params.get("by"))?.value ?? "routes";

  function show(next: { mode?: string; view?: string; by?: string }) {
    setParams({ mode, view, ...next }, { replace: true });
  }

  let body: ReactNode;
  if (view === "notices") body = <Insights />;
  else if (view === "nta") body = <BusPublished />;
  else if (mode === "rail" && loading) body = <Empty>Checking your plan…</Empty>;
  else if (mode === "rail" && !paid)
    body = (
      <Card>
        <Empty>
          <Icon name="lock" className="size-5" />
          <span>
            Rail figures come with Coffee Club and Pro. Bus figures are free, and so are live trains
            and station boards.{" "}
            <Link className="underline" to="/pricing">
              See plans
            </Link>
          </span>
        </Empty>
      </Card>
    );
  else if (view === "overview") body = mode === "rail" ? <RailHistory /> : <BusHistoryPanel />;
  else if (mode === "bus") body = by === "stops" ? <BusStopRankings /> : <BusRouteRankings />;
  else if (by === "now") body = <CountryBoard limit={120} minutes={60} />;
  else if (by === "stops")
    body = (
      <Card title="Stations running latest">
        <StationTable
          onStationSelect={({ stationCode }) => void navigate(stopPath("rail", stationCode))}
        />
      </Card>
    );
  else body = <RailRouteRankings />;

  return (
    <div className="page">
      <div className="page-inner">
        <PageHeader
          eyebrow="Data"
          title={
            <>
              How late do they <em>run?</em>
            </>
          }
          actions={
            paid ? (
              <Link className="btn btn-quiet min-h-11" to="/chat">
                <Icon name="chat" />
                Ask the assistant
              </Link>
            ) : undefined
          }
        />
        <div className="data-filters">
          <Segmented
            label="Transport"
            options={[
              { value: "bus", label: "Buses" },
              { value: "rail", label: "Trains" },
            ]}
            value={mode}
            onChange={(next) => show({ mode: next })}
          />
          <Segmented
            label="Figures"
            options={[
              { value: "overview", label: "Overview" },
              { value: "compare", label: "Compare" },
              ...(mode === "bus" ? [{ value: "nta", label: "NTA figures" }] : []),
              ...(admin ? [{ value: "notices", label: "Notices" }] : []),
            ]}
            value={view}
            onChange={(next) => show({ view: next })}
          />
          {view === "compare" && (mode === "bus" || paid) ? (
            <Segmented
              label="Compare"
              options={compareOptions[mode]}
              value={by}
              onChange={(next) => show({ by: next })}
            />
          ) : null}
        </div>
        <Suspense fallback={<Empty className="!min-h-72">Loading…</Empty>}>{body}</Suspense>
        {mode === "bus" && view !== "notices" ? <BusAttribution /> : null}
      </div>
    </div>
  );
}
