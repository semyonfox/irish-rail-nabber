import StationTable from "../components/StationTable";
import { Card, PageHeader } from "../components/ui";
import { useState } from "react";
import { readStations, type SavedStation } from "../utils/savedStations";
import StationDetail from "../components/StationDetail";

export default function Stations() {
  const [station, setStation] = useState<SavedStation | null>(null);
  const saved = readStations();
  return (
    <div className="page stations-page">
      <div className="page-inner">
        <PageHeader
          eyebrow="Stations"
          title={
            <>
              Station <em>performance</em>
            </>
          }
          description="Search by name or code, then select a station to open departures. The table shows delay statistics for the selected window."
        />
        {saved.length > 0 && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm text-muted">Saved</span>
            {saved.map((item) => (
              <button
                key={item.stationCode}
                type="button"
                className="btn btn-quiet min-h-11"
                onClick={() => setStation(item)}
              >
                {item.stationDesc}
              </button>
            ))}
          </div>
        )}
        <Card index={1}>
          <StationTable onStationSelect={setStation} />
        </Card>
        {station ? (
          <StationDetail
            key={station.stationCode}
            station={station}
            onClose={() => setStation(null)}
          />
        ) : null}
      </div>
    </div>
  );
}
