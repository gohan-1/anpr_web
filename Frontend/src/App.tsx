import { NavLink, Outlet, Route, Routes } from "react-router-dom";
import { RequireAuth, useAuth } from "./auth.tsx";
import Login from "./pages/Login.jsx";
import Dashboard from "./pages/Dashboard.jsx";
import Folders from "./pages/Folders.jsx";
import Review from "./pages/Review.jsx";
import Bots from "./pages/Bots.jsx";
import Pipeline from "./pages/Pipeline.jsx";
import Logs from "./pages/Logs.jsx";
import Flow from "./pages/Flow.jsx";
import RoutesPage from "./pages/Routes.jsx";
import OcrReport from "./pages/OcrReport.jsx";
import Tuning from "./pages/Tuning.jsx";
import Tickets from "./pages/Tickets.jsx";
import TicketList from "./pages/TicketList.jsx";
import TicketDetail from "./pages/TicketDetail.jsx";
import Compare from "./pages/Compare.jsx";
import EnvBadge, { ReadOnlyBanner } from "./components/EnvBadge.jsx";
import Icon from "./components/Icon.jsx";


export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<RequireAuth><Layout /></RequireAuth>}>
        <Route index element={<Dashboard />} />
        <Route path="pipeline" element={<Pipeline />} />
        <Route path="flow" element={<Flow />} />
        <Route path="tickets" element={<Tickets />} />
        <Route path="tickets/:type" element={<TicketList />} />
        <Route path="tickets/:type/:id" element={<TicketDetail />} />
        <Route path="routes" element={<RoutesPage />} />
        <Route path="ocr-report" element={<OcrReport />} />
        <Route path="tuning" element={<Tuning />} />
        <Route path="compare" element={<Compare />} />
        <Route path="folders" element={<Folders />} />
        <Route path="folders/:id" element={<Review />} />
        <Route path="review" element={<Review />} />
        <Route path="bots" element={<Bots />} />
        <Route path="logs" element={<Logs />} />
      </Route>
    </Routes>
  );
}

const NAV = [
  { to: "/", label: "Overview", icon: "home", end: true },
  { to: "/tickets", label: "Tickets", icon: "folder", end: true },
  { to: "/tickets/trip", label: "Trip", sub: true },
  { to: "/tickets/llm", label: "LLM", sub: true },
  { to: "/tickets/manual", label: "Manual review", sub: true },
  { to: "/tickets/discard", label: "Discarded", sub: true },
  { to: "/tickets/wrong_direction", label: "Wrong direction", sub: true },
  { to: "/tickets/failed", label: "Failed", sub: true },
  { to: "/pipeline", label: "Pipeline", icon: "flow" },
  { to: "/flow", label: "Live flow", icon: "pulse" },
  { to: "/routes", label: "Where folders went", icon: "split" },
  { to: "/ocr-report", label: "OCR report", icon: "chart" },
  { to: "/tuning", label: "Tuning", icon: "tune" },
  { to: "/compare", label: "Compare", icon: "split" },
  { to: "/folders", label: "Folders", icon: "folder" },
  { to: "/bots", label: "Bots", icon: "bot" },
  { to: "/logs", label: "Logs", icon: "log" },
  // Review hidden: decisions are switched off, bots only read and save OCR results.
];

function Layout() {
  const { username, logout } = useAuth();

  return (
    <div className="shell">
      <aside className="side">
        <NavLink to="/" className="brand">Plate check</NavLink>
        <EnvBadge />
        <nav className="sidenav" aria-label="Main">
          {NAV.map((n) => (
            <NavLink key={n.to} to={n.to} end={n.end} className={n.sub ? "sidenav__sub" : undefined}>
              {n.icon && <Icon name={n.icon} />} <span>{n.label}</span>
            </NavLink>
          ))}
        </nav>
        <div className="side__foot">
          <span className="who" title="Signed in as">
            <Icon name="user" /> {username}
          </span>
          <button className="linkbtn" onClick={logout}>Sign out</button>
        </div>
      </aside>
      <main className="page">
        <ReadOnlyBanner />
        <Outlet />
      </main>
    </div>
  );
}
