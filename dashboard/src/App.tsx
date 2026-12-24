import { lazy, Suspense, useState } from "react";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import GraphqlProvider from "./graphql/GraphqlProvider";
import { AuthProvider } from "./auth/AuthProvider";
import ProtectedRoute from "./auth/ProtectedRoute";
import Layout from "./components/Layout";
import LiveMap from "./pages/LiveMap";
import type { Trip } from "./utils/trip";

const LoginPage = lazy(() => import("./auth/LoginPage"));
const RegisterPage = lazy(() => import("./auth/RegisterPage"));
const AccountPage = lazy(() => import("./billing/AccountPage"));
const PricingPage = lazy(() => import("./billing/PricingPage"));
const ChatAssistant = lazy(() => import("./pages/ChatAssistant"));
const MyTrip = lazy(() => import("./pages/Trip"));
const Stations = lazy(() => import("./pages/Stations"));
const Buses = lazy(() => import("./pages/Buses"));
const BusRoutes = lazy(() => import("./pages/BusRoutes"));
const BusRouteDetail = lazy(() => import("./pages/BusRouteDetail"));
const BusJourneyDetail = lazy(() => import("./pages/BusJourneyDetail"));
const BusStopDetail = lazy(() => import("./pages/BusStopDetail"));
const BusHistory = lazy(() => import("./pages/BusHistory"));
const BusPublished = lazy(() => import("./pages/BusPublished"));
const Analytics = lazy(() => import("./pages/Analytics"));
const Insights = lazy(() => import("./pages/Insights"));
const History = lazy(() => import("./pages/History"));

function RouteFallback() {
  return (
    <div className="empty h-full" role="status">
      Loading…
    </div>
  );
}
export default function App() {
  const [swapThisVisit, setSwapThisVisit] = useState<Trip>();
  return (
    <BrowserRouter>
      <AuthProvider>
        <GraphqlProvider>
          <Suspense fallback={<RouteFallback />}>
            <Routes>
              <Route element={<Layout />}>
                <Route index element={<LiveMap />} />
                <Route
                  path="trip"
                  element={
                    <MyTrip swapThisVisit={swapThisVisit} setSwapThisVisit={setSwapThisVisit} />
                  }
                />
                <Route path="stations" element={<Stations />} />
                <Route path="buses" element={<Buses />} />
                <Route path="buses/stops" element={<Buses view="stops" />} />
                <Route path="buses/network" element={<Buses view="network" />} />
                <Route path="buses/routes" element={<BusRoutes />} />
                <Route path="buses/routes/:feedVersionId/:routeId" element={<BusRouteDetail />} />
                <Route
                  path="buses/routes/:feedVersionId/:routeId/journeys/:tripInstanceKey"
                  element={<BusJourneyDetail />}
                />
                <Route path="buses/stops/:feedVersionId/:stopId" element={<BusStopDetail />} />
                <Route path="buses/history" element={<BusHistory />} />
                <Route path="buses/published" element={<BusPublished />} />
                {/* clerk walks multi-step flows under these paths */}
                <Route path="login/*" element={<LoginPage />} />
                <Route path="register/*" element={<RegisterPage />} />
                <Route path="pricing" element={<PricingPage />} />
                <Route
                  path="*"
                  element={
                    <div className="page">
                      <div className="page-inner">
                        <h1 className="page-title">Page not found</h1>
                        <p>Choose Rail or Bus to return to live transport.</p>
                      </div>
                    </div>
                  }
                />
                <Route
                  path="analytics"
                  element={
                    <ProtectedRoute requirePaid>
                      <Analytics />
                    </ProtectedRoute>
                  }
                />
                <Route
                  path="insights"
                  element={
                    <ProtectedRoute requireAdmin>
                      <Insights />
                    </ProtectedRoute>
                  }
                />
                <Route
                  path="history"
                  element={
                    <ProtectedRoute requirePaid>
                      <History />
                    </ProtectedRoute>
                  }
                />
                <Route
                  path="chat"
                  element={
                    <ProtectedRoute requirePaid>
                      <ChatAssistant />
                    </ProtectedRoute>
                  }
                />
                <Route
                  path="account"
                  element={
                    <ProtectedRoute>
                      <AccountPage />
                    </ProtectedRoute>
                  }
                />
              </Route>
            </Routes>
          </Suspense>
        </GraphqlProvider>
      </AuthProvider>
    </BrowserRouter>
  );
}
