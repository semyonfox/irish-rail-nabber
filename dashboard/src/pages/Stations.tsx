import StationTable from "../components/StationTable";
import { Card, PageHeader } from "../components/ui";
import { useSearchParams } from "react-router-dom";
import Picker from "../components/Picker";
import RequestError from "../components/RequestError";
import type { Station } from "../components/TripPicker";
import { STATIONS } from "../graphql/queries";
import { readStations } from "../utils/savedStations";
import { usePollingQuery } from "../utils/usePollingQuery";
import StationDetail from "../components/StationDetail";

export default function Stations() {
  const [params, setParams] = useSearchParams();
  const code = params.get("station")?.trim().toUpperCase() ?? "";
  const [{ data, error }, retry] = usePollingQuery<{ stations: Station[] }>({ query: STATIONS });
  const saved = readStations();
  const mainCode = (value: string) =>
    data?.stations.find((item) => item.stationCode === value)?.mainCode ?? value;
  const known = new Set(saved.map((item) => mainCode(item.stationCode)));
  const options = data?.stations
    .filter((item) => item.stationCode === item.mainCode)
    .map(({ stationCode, stationDesc }) => ({
      value: stationCode,
      label: stationDesc,
      meta: stationCode,
      group: known.size === 0 ? undefined : known.has(stationCode) ? "Saved" : "All stations",
    }));
  const station = data?.stations.find((item) => item.stationCode === code);

  function show(value: string) {
    setParams(value ? { station: value } : {});
  }

  return (
    <div className="page stations-page">
      <div className="page-inner">
        <PageHeader
          eyebrow="Stations"
          title={
            <>
              Station <em>boards</em>
            </>
          }
          description="Find a station to see its departures and arrivals."
        />
        <Card index={0}>
          <div className="flex flex-wrap items-center gap-3 p-4 sm:px-5">
            <Picker
              label="Find a station"
              className="control picker-trigger w-full sm:w-80"
              value={mainCode(code)}
              options={
                options && [
                  ...options.filter((option) => option.group === "Saved"),
                  ...options.filter((option) => option.group !== "Saved"),
                ]
              }
              placeholder="Find a station"
              emptyText="No matching stations. Try another name or code."
              problem={
                error && !data ? (
                  <RequestError
                    bare
                    error={error}
                    title="Couldn’t load stations"
                    onRetry={() => retry({ requestPolicy: "network-only" })}
                  />
                ) : undefined
              }
              onChange={({ value }) => show(value)}
            />
            {saved.map((item) => (
              <button
                key={item.stationCode}
                type="button"
                className="btn btn-quiet min-h-11"
                onClick={() => show(item.stationCode)}
              >
                {item.stationDesc}
              </button>
            ))}
          </div>
        </Card>
        {station ? (
          <StationDetail key={station.stationCode} station={station} onClose={() => show("")} />
        ) : null}
        <Card
          index={1}
          title="Delay ranking"
          description="Which stations run latest, over the time you choose."
        >
          <StationTable onStationSelect={({ stationCode }) => show(stationCode)} />
        </Card>
      </div>
    </div>
  );
}
