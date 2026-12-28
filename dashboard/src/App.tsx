import { lazy, Suspense, useState } from "react";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import GraphqlProvider from "./graphql/GraphqlProvider";
import { AuthProvider } from "./auth/AuthProvider";
import ProtectedRoute from "./auth/ProtectedRoute";
import Layout from "./components/Layout";
import Live from "./pages/Live";
import Moved from "./pages/Moved";
import type { Trip } from "./utils/trip";

const LoginPage = lazy(() => import("./auth/LoginPage"));
const RegisterPage = lazy(() => import("./auth/RegisterPage"));
const AccountPage = lazy(() => import("./billing/AccountPage"));
const PricingPage = lazy(() => import("./billing/PricingPage"));
const ChatAssistant = lazy(() => import("./pages/ChatAssistant"));
const MyTrip = lazy(() => import("./pages/Trip"));
const Stop = lazy(() => import("./pages/Stop"));
const Service = lazy(() => import("./pages/Service"));
const Data = lazy(() => import("./pages/Data"));
const BusRouteDetail = lazy(() => import("./pages/BusRouteDetail"));
const BusJourneyDetail = lazy(() => import("./pages/BusJourneyDetail"));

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
                <Route element={<Live />}>
                  <Route index element={null} />
                  <Route path="stop/:mode/:id" element={<Stop />} />
                  <Route path="live/:mode/:id" element={<Service />} />
                </Route>
                <Route
                  path="trip"
                  element={
                    <MyTrip swapThisVisit={swapThisVisit} setSwapThisVisit={setSwapThisVisit} />
                  }
                />
                <Route path="data" element={<Data />} />
                <Route path="buses/routes/:feedVersionId/:routeId" element={<BusRouteDetail />} />
                <Route
                  path="buses/routes/:feedVersionId/:routeId/journeys/:tripInstanceKey"
                  element={<BusJourneyDetail />}
                />
                {/* clerk walks multi-step flows under these paths */}
                <Route path="login/*" element={<LoginPage />} />
                <Route path="register/*" element={<RegisterPage />} />
                <Route path="pricing" element={<PricingPage />} />
                {[
                  "stations",
                  "analytics",
                  "history",
                  "insights",
                  "buses",
                  "buses/stops",
                  "buses/stops/:feedVersionId/:stopId",
                  "buses/routes",
                  "buses/network",
                  "buses/history",
                  "buses/published",
                ].map((path) => (
                  <Route key={path} path={path} element={<Moved />} />
                ))}
                <Route
                  path="*"
                  element={
                    <div className="page">
                      <div className="page-inner">
                        <h1 className="page-title">Page not found</h1>
                        <p>Choose Live to find a stop, station or route.</p>
                      </div>
                    </div>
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
