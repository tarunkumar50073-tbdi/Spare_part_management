import React, { useEffect, useState } from "react";
import { Outlet, useLocation } from "react-router-dom";
import Sidebar from "../components/Sidebar.jsx";
import { useStores } from "../context/StoreContext.jsx";
import Topbar from "../components/Topbar.jsx";
import BackToTop from "../components/BackToTop.jsx";
import AssistantWidget from "../components/AssistantWidget.jsx";
import ErrorBoundary from "../components/ErrorBoundary.jsx";
import CommandPalette from "../components/CommandPalette.jsx";
import AttentionPopup from "../components/AttentionPopup.jsx";
import useRealtime from "../hooks/useRealtime.js";
import { PartDrawerProvider } from "../context/PartDrawerContext.jsx";
import { SCALE_EVENT, applyScale, clearScale } from "../lib/displayScale.js";

// The app fitted to this screen (lib/displayScale.js): applied while the
// signed-in shell is up, again when the window is resized or this PC's size is
// changed, and taken off when it unmounts (sign-out, the TV Live Board, the
// kiosk), which size themselves.
function useDisplayScale() {
  useEffect(() => {
    applyScale();
    let t;
    const onResize = () => { clearTimeout(t); t = setTimeout(applyScale, 150); };
    window.addEventListener("resize", onResize);
    window.addEventListener(SCALE_EVENT, applyScale);
    return () => {
      clearTimeout(t);
      window.removeEventListener("resize", onResize);
      window.removeEventListener(SCALE_EVENT, applyScale);
      clearScale();
    };
  }, []);
}

const TITLES = {
  "/dashboard": "Child Parts Store",
  "/store/MAINTENANCE": "Spare Parts Store",
  "/gate-entry": "Gate Entry",
  "/srvs": "SRV Workflow",
  "/put-away": "Pending Rack Allocation",
  "/holding-area": "Holding Area",
  "/store-stock": "Store Stock",
  "/scan-part": "Scan Part",
  "/scan-audit": "Scan Audit",
  "/spare-part-history": "Part Ledger",
  "/reports": "Reports",
  "/audit-trail": "Audit Trail",
  "/parts": "Part Master",
  "/part-photos": "Photo Mode",
  "/suppliers": "Supplier Master",
  "/stock-count": "Daily Stock Count",
  "/rack-bins": "Rack/Bin Master",
  "/inventory-overview": "Inventory Overview",
  "/supplier-vehicles": "Supplier Vehicle Management",
  "/vehicle-in-out": "Vehicle In / Out",
  "/admin": "User Management",
  "/rights-matrix": "Rights Matrix",
  "/settings": "Settings",
  "/store-stock-spare": "Store Stock",
  "/spare-erp-gap": "ERP vs App",
  "/departments": "Department Emails",
  "/services": "All Services",
  "/inventory-control": "Critical · Reorder · Excess",
  "/consumption": "Issue Register",
  "/receiving": "Receiving & GRN",
  "/short-rejection": "Short Receiving",
  "/challans": "Urgent Challan Register",
  "/erp-control": "ERP Control Center",
  "/data-quality": "Data Quality",
  "/notifications": "Notification Center",
  "/work-queue": "Work Queue",
  "/action-tracker": "Action Tracker",
  "/email/control-center": "Control Center",
  "/email/workflows": "Workflow Center",
  "/email/configuration": "Email Configuration",
  "/email/templates": "Email Templates",
  "/email/send": "Send Email Alert",
  "/email/queue": "Email Queue",
  "/email/logs": "Email Logs",
  "/email/rules": "Notification Rules",
  "/email/reminders": "Reminder & Escalation",
  "/employees": "Employee Master",
};

// Below this width the full rail (w-64) would leave a phone or small tablet a
// sliver of page, so the rail starts squeezed there whatever was saved.
const NARROW = "(max-width: 767px)";
function useNarrow() {
  const [narrow, setNarrow] = useState(() => {
    try { return window.matchMedia(NARROW).matches; } catch { return false; }
  });
  useEffect(() => {
    let mq;
    try { mq = window.matchMedia(NARROW); } catch { return undefined; }
    const on = (e) => setNarrow(e.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return narrow;
}

export default function MainLayout() {
  useDisplayScale();
  // A persistent rail that squeezes to an icon-only strip and expands back; the
  // Topbar's panel icon toggles it, and the choice is remembered across reloads.
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem("dx_sidebar_collapsed") === "1"; } catch { return false; }
  });
  // On a narrow screen the rail is squeezed by default and the toggle opens it
  // for that visit only — the saved desktop preference is left alone.
  const narrow = useNarrow();
  const [narrowOpen, setNarrowOpen] = useState(false);
  const toggleSidebar = () => {
    if (narrow) { setNarrowOpen((o) => !o); return; }
    setCollapsed((c) => {
      const next = !c;
      try { localStorage.setItem("dx_sidebar_collapsed", next ? "1" : "0"); } catch { /* ignore */ }
      return next;
    });
  };
  const railCollapsed = narrow ? !narrowOpen : collapsed;

  const location = useLocation();
  // A page change with no dialog left open never keeps the page locked
  // (2 Dec 2026: "scroll bar gayab ... keyboard arrow se bhi niche nhi aa rha").
  useEffect(() => {
    const id = setTimeout(() => {
      if (!document.querySelector('[role="dialog"]') && document.body.style.overflow === "hidden") {
        document.body.style.overflow = "";
      }
    }, 300);
    return () => clearTimeout(id);
  }, [location.pathname]);
  useRealtime();   // one SSE connection for the whole shell
  const { activeStore } = useStores();
  // On a section page the heading is that section's own name (Maintenance …),
  // read from the store master by the id in the path.
  const sectionMatch = location.pathname.match(/^\/store\/[^/]+\/(\d+)$/);
  const section = sectionMatch && (activeStore?.sections || []).find((s) => String(s.id) === sectionMatch[1]);
  // On a section GROUP page the heading is the group's name (Tool Room), read
  // straight from the path (it is the group, not any one section).
  const groupMatch = location.pathname.match(/^\/store\/[^/]+\/group\/([^/]+)$/);
  const groupTitle = groupMatch && decodeURIComponent(groupMatch[1]);
  // The dashboard is one route shared by every store, so its heading comes
  // from whichever store is in scope rather than from the path.
  const title = section
    ? section.name
    : groupTitle
      ? groupTitle
      : location.pathname === "/dashboard"
        ? activeStore?.name || "Store Dashboard"
        : TITLES[location.pathname] || "TBDI Digital SMP";

  return (
    // One part drawer for every screen in the shell (and Ctrl+K) — see
    // context/PartDrawerContext.
    <PartDrawerProvider>
    <div className="min-h-screen flex">
      <Sidebar collapsed={railCollapsed} onToggle={toggleSidebar} />
      <div className="flex-1 flex flex-col min-w-0">
        {/* The global part search is in the header on every screen — including
            sections — so the top bar reads the same everywhere. */}
        <Topbar title={title} />
        {/* Now the rail is an overlay, the content spans the full width — cap and
            centre it so the cards keep their intended density (a huge gap opened
            in the KPI tiles once they stretched edge to edge). */}
        {/* Room at the foot of every page for the floating TO TOP button and
            the Store Saathi round (10 Nov 2026: "ye top par jaane wala button
            yhan aata h jisse forwerd buttion dikhayi nhi deta"): scrolled to the
            end, a table's Previous / Next and "Page 1 of 3" sit above them. */}
        <main className="flex-1 overflow-x-hidden">
          <div className="max-w-[1600px] mx-auto p-4 pb-28 lg:p-8 lg:pb-28">
            <ErrorBoundary resetKey={location.pathname}>
              <Outlet />
            </ErrorBoundary>
          </div>
        </main>
      </div>
      <BackToTop />
      <AssistantWidget />
      <CommandPalette />
      {/* Greets a sign-in with what needs attention (once per login). */}
      <AttentionPopup />
    </div>
    </PartDrawerProvider>
  );
}
