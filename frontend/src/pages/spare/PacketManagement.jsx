import React, { useEffect, useMemo, useState } from "react";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { Archive, CheckCircle2, ListOrdered, Package, Printer, QrCode, RotateCcw, Search, Undo2, XCircle } from "lucide-react";
import Modal from "../../components/Modal.jsx";
import ErrorState from "../../components/ErrorState.jsx";
import { useCan } from "../../components/Can.jsx";
import { useStores } from "../../context/StoreContext.jsx";
import { fmtDate, fmtStamp, num } from "../../lib/format.js";
import { packetService } from "../../services/packetService.js";
import { scanSearch } from "../../lib/scanText.js";
import useGunEnd from "../../hooks/useGunEnd.js";
import {
  CancelDialog, MakeLabelsDialog, PrintDialog, UnverifyDialog, VerifyDialog, errText,
} from "../../components/spare/PacketDialogs.jsx";

// Packets & QR Labels — the store's spec of 27 Oct 2026: ERP gate entry ->
// physical verification -> packet creation -> unique QR labels -> FIFO stock ->
// issue of whole packets (on Scan Part).
//
//   Receipts      every batch that came in — a spare part's ERP gate entry as
//                 the material arrives (28 Oct 2026: "gate entry k baad store
//                 verification k baad hi nikal de"), an ERP GRN accepted by
//                 quality with no gate receipt, or stock already on the shelf
//                 made into a batch: verify it, make its packets or unit
//                 labels, print them — or take the supplier's own box labels.
//                 A gate receipt's labels wait for ERP's QC before issue.
//   Old stock     the stock already on the shelf with no label, rack by rack
//                 (27 Oct 2026: "jo store me old stock pada h uske qr code bhi
//                 niklenge"): count it, pack it, print.
//   Labels & FIFO  the packets on the shelf, oldest receipt first — which to
//                 issue next; reprint a label, cancel one made by mistake.
//   Issued        the packets that went out: when, to whom, by whom, and any
//                 FIFO exception's reason.
//
// Stock is never changed here: it comes in when ERP accepts the GRN (ERP's own
// process — "store stock to erp api se update hoga") and goes out when a
// packet's QR is scanned on Scan Part -> Issue.

const TABS = [
  { key: "receipts", label: "Receipts", icon: Package },
  { key: "old", label: "Old stock", icon: Archive },
  // "Labels & FIFO" (14 Nov 2026): every labelled packet and individual piece, not only packets.
  { key: "packets", label: "Labels & FIFO", icon: ListOrdered },
  { key: "issued", label: "Issued", icon: Undo2 },
];
const RECEIPT_FILTERS = [
  { key: "", label: "All" }, { key: "PENDING", label: "To verify" },
  { key: "TO_PACK", label: "To pack" }, { key: "PACKED", label: "Packed" },
];
const VERIFY_PILL = {
  PENDING: "bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-200",
  VERIFIED: "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300",
  MISMATCH: "bg-rose-100 text-rose-700 dark:bg-rose-500/15 dark:text-rose-300",
};
const STATUS_PILL = {
  // A gate entry receipt's label made before ERP's QC (28 Oct 2026): printed,
  // never issued, until ERP accepts the GRN.
  QC_PENDING: "bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-200",
  AVAILABLE: "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300",
  ISSUED: "bg-slate-100 text-slate-600 dark:bg-navy-800 dark:text-slate-300",
  CANCELLED: "bg-rose-100 text-rose-700 dark:bg-rose-500/15 dark:text-rose-300",
};

function useDebounced(text, ms = 300) {
  const [v, setV] = useState(text);
  useEffect(() => { const t = setTimeout(() => setV(text.trim()), ms); return () => clearTimeout(t); }, [text, ms]);
  return v;
}

function SearchBox({ value, onChange, placeholder, onScan }) {
  // A scanner's burst (with or without Enter) or an Enter typed by hand is a
  // scan: onScan gets the text, so the tab can open the one part it found.
  const gun = useGunEnd(() => onScan?.(value));
  return (
    <span className="relative">
      <Search size={14} aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400" />
      <input className="input-field w-72 py-1.5 pl-8 text-[13px]" value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder}
        onKeyDown={(e) => { gun(e); if (e.key === "Enter") onScan?.(e.currentTarget.value); }} />
    </span>
  );
}

// Scan a part's QR (or a label) on Receipts / Old stock and its label dialog
// opens by itself when exactly one row there needs it (13 Nov 2026: "scan
// karte hi ... dialog apne aap khul jaaye"); the dialog then starts on Small
// parts packet for a part with a Pkt Qty, Individual part for the rest.
// Several rows, or none, leave the list as it is.
function useScanOpen(q, list, actionOf, open) {
  const [want, setWant] = useState(null);
  const scanned = (text) => setWant(scanSearch((text || "").trim(), "part") || null);
  useEffect(() => {
    if (!want || want !== q || !list.data || list.isFetching) return;
    setWant(null);
    const todo = (list.data.rows || []).map((r) => [r, actionOf(r)]).filter(([, a]) => a);
    if (todo.length === 1) open(todo[0][0], todo[0][1]);
    else if (todo.length > 1) toast(`${todo.length} rows need labels — pick one`);
  }, [want, q, list.data, list.isFetching]); // eslint-disable-line react-hooks/exhaustive-deps
  return scanned;
}

function Pager({ data, page, setPage }) {
  if (!data || data.pages <= 1) return null;
  return (
    <div className="flex items-center justify-end gap-2 border-t border-slate-100 px-4 py-2 text-[12px] dark:border-navy-800">
      <span className="text-slate-400">Page {data.page} of {data.pages} · {num(data.total)}</span>
      <button type="button" className="btn-secondary py-1 text-[12px]" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
      <button type="button" className="btn-secondary py-1 text-[12px]" disabled={page >= data.pages} onClick={() => setPage(page + 1)}>Next</button>
    </div>
  );
}

const TH = ({ children, right }) => <th className={`whitespace-nowrap px-3 py-2.5 font-semibold ${right ? "text-right" : ""}`}>{children}</th>;
const PartCell = ({ part }) => (
  <td className="px-3 py-2.5"><div className="font-mono font-semibold">{part.part_no}</div>
    <div className="max-w-[220px] truncate text-[11px] text-slate-400" title={part.part_name}>{part.part_name}</div></td>
);

export default function PacketManagement() {
  const { activeCode } = useStores();
  const [tab, setTab] = useState("receipts");
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="flex items-center gap-2 text-lg font-bold text-slate-800 dark:text-white"><QrCode size={20} aria-hidden="true" /> Packets &amp; QR Labels</h2>
          <p className="mt-0.5 text-xs text-slate-400">
            Verify what came in, pack it with its own QR labels, and issue the oldest first — a packet goes out whole on Scan Part → Issue.
          </p>
        </div>
      </div>
      <div role="tablist" aria-label="Packets"
        className="inline-grid grid-cols-2 gap-1 rounded-xl border sm:grid-cols-4 border-slate-200 bg-white p-1 dark:border-navy-800 dark:bg-navy-900">
        {TABS.map((t) => (
          <button key={t.key} type="button" role="tab" aria-selected={tab === t.key} onClick={() => setTab(t.key)}
            className={`inline-flex items-center justify-center gap-2 rounded-lg px-4 py-2 text-sm font-semibold transition-colors ${tab === t.key
              ? "bg-toyotared text-white shadow-sm" : "text-slate-600 hover:bg-slate-50 dark:text-slate-300 dark:hover:bg-navy-800"}`}>
            <t.icon size={15} aria-hidden="true" /> {t.label}
          </button>
        ))}
      </div>
      {tab === "receipts" && <ReceiptsTab storeCode={activeCode} />}
      {tab === "old" && <OldStockTab storeCode={activeCode} />}
      {tab === "packets" && <PacketsTab storeCode={activeCode} />}
      {tab === "issued" && <IssuedTab storeCode={activeCode} />}
    </div>
  );
}

// ---- Receipts ----------------------------------------------------------------------------------

// The labels to print after packets are made: ours only — a box that carries
// the supplier's own label needs none.
const printable = (packets) => (packets || []).filter((p) => !p.supplier_code);
const STATUS_WORD = { AVAILABLE: "On the shelf", QC_PENDING: "Waiting for QC" };
const LABELLED = new Set(["AVAILABLE", "QC_PENDING"]);

function ReceiptsTab({ storeCode }) {
  const canCreate = useCan("spare_packets", "create");
  const canUpdate = useCan("spare_packets", "update");
  const canDelete = useCan("spare_packets", "delete");
  const qc = useQueryClient();
  const [status, setStatus] = useState("");
  const [typed, setTyped] = useState("");
  const q = scanSearch(useDebounced(typed), "part");   // a scanned label: its part no.
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [status, q]);
  const [dialog, setDialog] = useState(null);           // { kind: VERIFY | MAKE | PRINT, ... }
  const list = useQuery({
    queryKey: ["packets", "receipts", storeCode, status, q, page],
    queryFn: () => packetService.receipts({ store_code: storeCode, status: status || undefined, q: q || undefined, page, page_size: 25 },
      { silent: true }).then((r) => r.data.data),
    enabled: Boolean(storeCode),
    placeholderData: keepPreviousData,
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["packets"] });
  // The receipt's labels not printed yet; a printed one is reprinted from
  // Labels & FIFO, with a reason.
  const printNew = async (r) => {
    try {
      // Every unprinted label of this receipt, page by page: one page holds
      // at most 100, and a receipt can have hundreds (441 on 19 Nov 2026).
      const all = [];
      for (let page = 1; page <= 50; page += 1) {
        const res = await packetService.packets({ store_code: storeCode, receipt_id: r.id, unprinted: 1, page, page_size: 100 });
        const { rows: got, total } = res.data.data;
        all.push(...got);
        if (!got.length || all.length >= total) break;
      }
      const rows = printable(all.filter((p) => p.receipt.id === r.id && LABELLED.has(p.status) && !p.print_count));
      if (rows.length) setDialog({ kind: "PRINT", packets: rows });
      else toast("Every label of this receipt is printed (or on the supplier's label) — reprint one from Labels & FIFO");
    } catch (e) {
      toast.error(errText(e));
    }
  };
  const reopen = async (r) => {
    try {
      const res = await packetService.reopen(r.id);
      toast.success(res.data.message);
      refresh();
    } catch (e) {
      toast.error(errText(e));
    }
  };
  const made = (out) => {
    refresh();
    const rows = printable(out.packets);
    setDialog(rows.length ? { kind: "PRINT", packets: rows } : null);
  };
  const onScan = useScanOpen(q, list,
    (r) => (!canCreate || r.qc === "IN_COUNT" || r.loose_note ? null
      : r.verify_status === "PENDING" ? "VERIFY" : r.to_pack > 0 ? "MAKE" : null),
    (r, kind) => setDialog({ kind, receipt: r }));
  return (
    <div className="card p-0">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-4 py-3 dark:border-navy-800">
        <div className="flex flex-wrap gap-1">
          {RECEIPT_FILTERS.map((f) => (
            <button key={f.key} type="button" onClick={() => setStatus(f.key)} aria-pressed={status === f.key}
              className={`rounded-full px-3 py-1 text-[12px] font-semibold ${status === f.key ? "bg-navy-900 text-white dark:bg-white dark:text-navy-900" : "bg-slate-100 text-slate-600 dark:bg-navy-800 dark:text-slate-300"}`}>
              {f.label}
            </button>
          ))}
        </div>
        <SearchBox value={typed} onChange={setTyped} placeholder="Part, GRN, gate entry, supplier…" onScan={onScan} />
      </div>
      {list.isError ? <div className="p-4"><ErrorState title="Receipts did not load" message={errText(list.error)} onRetry={() => list.refetch()} /></div> : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[980px] text-left text-[12.5px]">
            <thead className="bg-slate-50 text-[11px] uppercase tracking-wide text-slate-500 dark:bg-navy-950/40 dark:text-slate-400">
              <tr><TH>Received</TH><TH>Part</TH><TH>GRN No · Gate entry</TH><TH right>Received qty</TH><TH>Verification</TH><TH right>Labelled</TH><TH right>To pack</TH><TH /></tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-navy-800">
              {(list.data?.rows || []).map((r) => (
                <tr key={r.id} className="align-top text-slate-700 dark:text-slate-200">
                  <td className="whitespace-nowrap px-3 py-2.5">{fmtDate(r.received_on)}</td>
                  <PartCell part={r.part} />
                  <td className="px-3 py-2.5">
                    <div>{r.source === "OPENING" ? "Shelf stock" : <><span className="text-[11px] text-slate-400">GRN </span>{r.grn_no || r.erp_grn?.grn_no || "not yet"}</>}</div>
                    {r.source !== "OPENING" && <div className="text-[12px]"><span className="text-[11px] text-slate-400">Gate entry </span>{r.gate_entry_no || "—"}</div>}
                    {/* 1 Dec 2026: no GRN in ERP yet is "GRN pending" (Receiving → At gate, no GRN yet);
                        a GRN made but not accepted is "QC pending" with its GRN no. */}
                    {r.qc === "QC_PENDING" && !r.erp_grn && <span className="badge mt-0.5 bg-rose-100 text-rose-800 dark:bg-rose-500/15 dark:text-rose-200" title="Arrived at the gate; ERP has no GRN for it yet (Receiving → At gate, no GRN yet). Labels can be made and printed now; they are issued once ERP accepts the GRN">GRN pending in ERP</span>}
                    {r.qc === "QC_PENDING" && r.erp_grn && <span className="badge mt-0.5 bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-200" title="GRN made in ERP; quality has not accepted it yet. Labels are issued once ERP accepts the GRN">{r.erp_grn.accept_qty ? `Accepted in ERP · ${r.erp_grn.grn_no} · adds on next ERP read` : `QC pending in ERP · ${r.erp_grn.grn_no}`}</span>}
                    {r.qc === "ACCEPTED" && <span className="badge mt-0.5 bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300">Accepted {num(r.accepted_qty)} in ERP</span>}
                    {/* Came in before the part's stock count: already in that stock (5 Nov 2026). */}
                    {r.qc === "IN_COUNT" && <span className="badge mt-0.5 bg-slate-100 text-slate-600 dark:bg-slate-500/15 dark:text-slate-300" title="This material came in before the part's stock count and is already in that stock. To label it, use the Old stock tab.">In stock · counted {fmtDate(r.counted_on)}</span>}
                    <div className="max-w-[200px] truncate text-[11px] text-slate-400" title={r.supplier_name}>
                      {r.supplier_name || ""}
                    </div>
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right tabular">{num(r.qty)} {r.uom}</td>
                  <td className="px-3 py-2.5">
                    {r.qc === "IN_COUNT" ? (
                      <span className="badge bg-slate-100 text-slate-600 dark:bg-slate-500/15 dark:text-slate-300">Nothing to verify</span>
                    ) : (
                    <span className={`badge ${VERIFY_PILL[r.verify_status]}`}>
                      {r.verify_status === "PENDING" ? "To verify" : r.verify_status === "VERIFIED" ? `Verified ${num(r.verified_qty)}` : `Counted ${num(r.verified_qty)}`}
                    </span>
                    )}
                    {r.verify_status === "MISMATCH" && <div className="mt-0.5 max-w-[180px] truncate text-[11px] text-rose-600" title={r.verify_remarks}>{r.verify_remarks}</div>}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right tabular">
                    {num(r.packed_qty)}<div className="text-[11px] text-slate-400">{r.packets.qc_pending ? `${r.packets.qc_pending} waiting for QC · ` : ""}{r.packets.available} on shelf · {r.packets.issued} issued</div>
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right font-semibold tabular">
                    {r.loose_note ? <span className="badge bg-sky-100 text-sky-800 dark:bg-sky-500/15 dark:text-sky-200" title={r.loose_note}>Kept loose</span>
                      : r.verify_status === "PENDING" ? "—" : num(r.to_pack)}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right">
                    <div className="flex flex-col items-end gap-1">
                      {r.qc === "IN_COUNT" && <span className="text-[11px] text-slate-400">Label from Old stock</span>}
                      {canCreate && r.qc !== "IN_COUNT" && (r.verify_status === "PENDING" ? (
                        <button type="button" className="btn-primary py-1 text-[12px]" onClick={() => setDialog({ kind: "VERIFY", receipt: r })}>
                          <CheckCircle2 size={13} aria-hidden="true" /> Verify
                        </button>
                      ) : r.to_pack > 0 && (
                        <button type="button" className="btn-primary py-1 text-[12px]" onClick={() => setDialog({ kind: "MAKE", receipt: r })}>
                          <Package size={13} aria-hidden="true" /> Make labels
                        </button>
                      ))}
                      {canCreate && (r.packets.available > 0 || r.packets.qc_pending > 0) && (
                        <button type="button" className="text-[12px] font-semibold text-toyotared hover:underline"
                          onClick={() => printNew(r)}>
                          <Printer size={12} aria-hidden="true" className="mr-1 inline" />Print labels
                        </button>
                      )}
                      {canUpdate && r.loose_note && (
                        <button type="button" className="text-[11px] text-slate-500 hover:underline" onClick={() => reopen(r)}
                          title="Supplier code on every box — mapped to the part. Pack it after all?">
                          <RotateCcw size={11} aria-hidden="true" className="mr-1 inline" />Pack after all
                        </button>
                      )}
                      {canCreate && r.verify_status !== "PENDING" && r.packed_qty === 0 && !r.loose_note && (
                        <button type="button" className="text-[11px] text-slate-500 hover:underline" onClick={() => setDialog({ kind: "VERIFY", receipt: r })}>Recount</button>
                      )}
                      {/* Verified by mistake (wrong receipt, a test): back to To verify,
                          with a reason — only while none of its labels is live. */}
                      {canDelete && r.verify_status !== "PENDING" && !r.loose_note
                        && (r.packets.available || 0) + (r.packets.issued || 0) + (r.packets.qc_pending || 0) === 0 && (
                        <button type="button" className="text-[11px] text-rose-600 hover:underline"
                          onClick={() => setDialog({ kind: "UNVERIFY", receipt: r })}>
                          <Undo2 size={11} aria-hidden="true" className="mr-1 inline" />Undo verify
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {list.data && list.data.total === 0 && (
            <p className="px-4 py-8 text-center text-sm text-slate-400">
              {q || status ? "No receipt matches." : "No receipt yet — a spare part's ERP gate entry shows here as the material arrives. Stock already on the shelf is labelled from Old stock."}
            </p>
          )}
        </div>
      )}
      <Pager data={list.data} page={page} setPage={setPage} />
      {!canCreate && <p className="border-t border-slate-100 px-4 py-2 text-[12px] text-amber-700 dark:border-navy-800">Verifying and making labels need the Packets &amp; QR Labels create right.</p>}

      {dialog?.kind === "VERIFY" && (
        <VerifyDialog receipt={dialog.receipt} onClose={() => setDialog(null)}
          onDone={(r) => { refresh(); setDialog(r.to_pack > 0 ? { kind: "MAKE", receipt: r } : null); }} />
      )}
      {dialog?.kind === "UNVERIFY" && (
        <UnverifyDialog receipt={dialog.receipt} onClose={() => setDialog(null)} onDone={refresh} />
      )}
      {dialog?.kind === "MAKE" && (
        <MakeLabelsDialog receipt={dialog.receipt} onClose={() => setDialog(null)} onMade={made}
          onKeptLoose={() => { refresh(); setDialog(null); }} />
      )}
      {dialog?.kind === "PRINT" && dialog.packets?.length > 0 && (
        <PrintDialog packets={dialog.packets} onClose={() => setDialog(null)} onDone={refresh} />
      )}
    </div>
  );
}

// ---- Old stock -----------------------------------------------------------------------------------
//
// The stock already on the shelf with no label, rack by rack — the walk the
// store makes: pick the section and the rack, count each part, pack it, print.
// What is waiting in a receipt is labelled from Receipts, so it is not counted
// here; a part whose supplier code is mapped scans as it is.

const OLD_SHOW = [{ key: "todo", label: "To label" }, { key: "done", label: "Done" }, { key: "all", label: "All" }];
const OLD_STATE = {
  TODO: ["To label", "bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-200"],
  PARTLY: ["Part labelled", "bg-orange-100 text-orange-800 dark:bg-orange-500/15 dark:text-orange-200"],
  DONE: ["Labelled", "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300"],
  RECEIPT: ["In Receipts", "bg-slate-100 text-slate-600 dark:bg-navy-800 dark:text-slate-300"],
  SUPPLIER: ["Supplier code", "bg-sky-100 text-sky-800 dark:bg-sky-500/15 dark:text-sky-200"],
};

function OldStockTab({ storeCode }) {
  const canCreate = useCan("spare_packets", "create");
  const qc = useQueryClient();
  const [section, setSection] = useState("");
  const [rack, setRack] = useState("");
  const [show, setShow] = useState("todo");
  const [typed, setTyped] = useState("");
  const q = scanSearch(useDebounced(typed), "part");   // a scanned label: its part no.
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [section, rack, show, q]);
  useEffect(() => { setRack(""); }, [section]);
  const [dialog, setDialog] = useState(null);           // { kind: MAKE | PRINT, ... }
  const list = useQuery({
    queryKey: ["packets", "old", storeCode, section, rack, show, q, page],
    queryFn: () => packetService.oldStock({ store_code: storeCode, section_id: section || undefined, rack: rack || undefined,
      show, q: q || undefined, page, page_size: 50 }, { silent: true }).then((r) => r.data.data),
    enabled: Boolean(storeCode),
    placeholderData: keepPreviousData,
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["packets"] });
  const onScan = useScanOpen(q, list, (r) => (canCreate && r.to_label > 0 ? "MAKE" : null),
    (r) => setDialog({ kind: "MAKE", row: r }));
  const d = list.data;
  const sum = d?.summary;
  const pct = sum && sum.parts ? Math.round((sum.done / sum.parts) * 100) : 0;
  return (
    <div className="space-y-3">
      {sum && (
        <div className="card flex flex-wrap items-center gap-x-6 gap-y-2 py-3">
          <div className="min-w-[220px] flex-1">
            <p className="text-[12px] font-semibold text-slate-500">
              {rack ? `Rack ${rack}` : section ? (d.sections.find((x) => String(x.id) === String(section))?.name || "Section") : "Whole store"}
              {" "}— {num(sum.done)} of {num(sum.parts)} parts labelled
            </p>
            <div className="mt-1.5 h-2 overflow-hidden rounded-full bg-slate-100 dark:bg-navy-800" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
              <div className="h-full rounded-full bg-emerald-500" style={{ width: `${pct}%` }} />
            </div>
          </div>
          {[["To label", sum.to_do, "text-amber-700"], ["Part labelled", sum.partly, "text-orange-700"], ["Qty without label", sum.qty_to_label, "text-slate-800 dark:text-white"]].map(([l, v, c]) => (
            <div key={l}><p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{l}</p>
              <p className={`text-lg font-bold tabular ${c}`}>{num(v)}</p></div>
          ))}
        </div>
      )}
      <div className="card p-0">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-4 py-3 dark:border-navy-800">
          <div className="flex flex-wrap items-center gap-2">
            <select className="input-field py-1.5 text-[13px] sm:w-auto" value={section} onChange={(e) => setSection(e.target.value)} aria-label="Section">
              <option value="">All sections</option>
              {(d?.sections || []).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
            </select>
            <select className="input-field py-1.5 text-[13px] sm:w-auto" value={rack} onChange={(e) => setRack(e.target.value)} aria-label="Rack">
              <option value="">All racks</option>
              {(d?.racks || []).map((r) => <option key={r.rack} value={r.rack}>{r.rack}{r.to_do ? ` — ${r.to_do} to label` : " — done"}</option>)}
            </select>
            {canCreate && rack && (
              <button type="button" className="btn-primary py-1.5 text-[12.5px]" onClick={() => setDialog({ kind: "RACK" })}>
                <QrCode size={13} aria-hidden="true" /> Label whole rack
              </button>
            )}
            {canCreate && (
              <button type="button" className="btn-secondary py-1.5 text-[12.5px]" onClick={() => setDialog({ kind: "RACK_PRINT" })}>
                <Printer size={13} aria-hidden="true" /> Print rack labels
              </button>
            )}
            <div className="flex flex-wrap gap-1">
              {OLD_SHOW.map((f) => (
                <button key={f.key} type="button" onClick={() => setShow(f.key)} aria-pressed={show === f.key}
                  className={`rounded-full px-3 py-1 text-[12px] font-semibold ${show === f.key ? "bg-navy-900 text-white dark:bg-white dark:text-navy-900" : "bg-slate-100 text-slate-600 dark:bg-navy-800 dark:text-slate-300"}`}>
                  {f.label}
                </button>
              ))}
            </div>
          </div>
          <SearchBox value={typed} onChange={setTyped} placeholder="Part, description, location…" onScan={onScan} />
        </div>
        {list.isError ? <div className="p-4"><ErrorState title="Old stock did not load" message={errText(list.error)} onRetry={() => list.refetch()} /></div> : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[940px] text-left text-[12.5px]">
              <thead className="bg-slate-50 text-[11px] uppercase tracking-wide text-slate-500 dark:bg-navy-950/40 dark:text-slate-400">
                <tr><TH>Location</TH><TH>Part</TH><TH>Section</TH><TH right>In Stock</TH><TH right>With label</TH><TH right>Without label</TH><TH>State</TH><TH /></tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-navy-800">
                {(d?.rows || []).map((r) => {
                  const [word, pill] = OLD_STATE[r.state] || [r.state, ""];
                  return (
                    <tr key={`${r.part.id}-${r.bin || ""}`} className="align-top text-slate-700 dark:text-slate-200">
                      <td className="whitespace-nowrap px-3 py-2.5"><div className="font-semibold">{r.part.location || "—"}</div>
                        <div className="text-[11px] text-slate-400">Rack {r.rack}{r.bin && <BinTag bin={r.bin} />}</div></td>
                      <PartCell part={r.part} />
                      <td className="px-3 py-2.5 text-[12px]">{r.part.section || "—"}</td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-right tabular">{num(r.on_hand)} {r.part.uom}
                        {r.bin && <div className="text-[11px] font-normal text-amber-700 dark:text-amber-300">fresh + rework together</div>}</td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-right tabular">{num(r.packed_available)}
                        {r.waiting_in_receipts > 0 && <div className="text-[11px] text-slate-400">{num(r.waiting_in_receipts)} in Receipts</div>}</td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-right font-semibold tabular">{num(r.to_label)}
                        {/* A part on two shelves (21 Nov 2026: "ye rework and fresh k lable same
                            same h kya"): one stock figure, shown on both lines - count each shelf. */}
                        {r.bin && <div className="text-[11px] font-normal text-amber-700 dark:text-amber-300">for both shelves — label what is on this one</div>}</td>
                      <td className="px-3 py-2.5"><span className={`badge ${pill}`}>{word}</span></td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-right">
                        {canCreate && r.to_label > 0 && (
                          <button type="button" className="btn-primary py-1 text-[12px]" onClick={() => setDialog({ kind: "MAKE", row: r })}>
                            <QrCode size={13} aria-hidden="true" /> Label
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {d && d.total === 0 && (
              <p className="px-4 py-8 text-center text-sm text-slate-400">
                {show === "todo" && !q ? "Nothing left to label here." : "No part matches."}
              </p>
            )}
          </div>
        )}
        <Pager data={d} page={page} setPage={setPage} />
        {!canCreate && <p className="border-t border-slate-100 px-4 py-2 text-[12px] text-amber-700 dark:border-navy-800">Labelling needs the Packets &amp; QR Labels create right.</p>}
      </div>
      {dialog?.kind === "RACK" && (
        <RackLabelDialog storeCode={storeCode} section={section} rack={rack} onClose={() => setDialog(null)}
          onMade={(out, partly) => {
            refresh();
            const rows = printable(out.packets);
            // Made: pick which to print - all ticked to start (21 Nov 2026).
            if (rows.length) setDialog({ kind: "RACK_PRINT", ticked: rows.map((p) => p.id) });
            else if (!partly) setDialog(null);
          }} />
      )}
      {dialog?.kind === "RACK_PRINT" && (
        <RackPrintDialog storeCode={storeCode} section={section} rack={rack} ticked={dialog.ticked}
          onClose={() => setDialog(null)} onDone={refresh} />
      )}
      {dialog?.kind === "MAKE" && (
        <MakeLabelsDialog old={dialog.row} onClose={() => setDialog(null)}
          onMade={(out) => { refresh(); const rows = printable(out.packets); setDialog(rows.length ? { kind: "PRINT", packets: rows } : null); }}
          onKeptLoose={() => { refresh(); setDialog(null); }} />
      )}
      {dialog?.kind === "PRINT" && dialog.packets?.length > 0 && (
        <PrintDialog packets={dialog.packets} onClose={() => setDialog(null)} onDone={refresh} />
      )}
    </div>
  );
}

// ---- print a rack's labels, picked by tick box (21 Nov 2026: "R-6 k lable bne the lekin print
// nhi huye kya wo 1 saath print ho sakte h" + "tick box ka option bhi taaki 2000 lable ki mujhe
// 50 selected nikalne ho to nikal saku") ------------------------------------------------------------
function RackPrintDialog({ storeCode, section: startSection, rack: startRack, ticked, onClose, onDone }) {
  const qc = useQueryClient();
  const [pick, setPick] = useState(startRack ? `${startSection || ""}|${startRack}` : "");
  const [withPrinted, setWithPrinted] = useState(false);
  const [typed, setTyped] = useState("");
  const [sel, setSel] = useState(() => new Set(ticked || []));
  const [printing, setPrinting] = useState(null);
  const [sectionId, rack] = pick ? pick.split("|") : ["", ""];
  const summary = useQuery({
    queryKey: ["packets", "rack-labels", "summary", storeCode, withPrinted],
    queryFn: () => packetService.rackLabels({ store_code: storeCode, printed: withPrinted ? 1 : undefined }).then((r) => r.data.data),
    enabled: Boolean(storeCode),
  });
  const list = useQuery({
    queryKey: ["packets", "rack-labels", storeCode, sectionId, rack, withPrinted],
    queryFn: () => packetService.rackLabels({ store_code: storeCode, rack, section_id: sectionId || undefined,
      printed: withPrinted ? 1 : undefined }).then((r) => r.data.data),
    enabled: Boolean(storeCode && rack),
  });
  const rows = useMemo(() => list.data?.rows || [], [list.data]);
  const words = typed.trim().toUpperCase();
  const shown = useMemo(() => (!words ? rows : rows.filter((p) => `${p.part.part_no} ${p.part.part_name || ""} ${p.location || ""} ${p.code}`
    .toUpperCase().includes(words))), [rows, words]);
  // One line a part (21 Nov 2026: "part wise dikhe kisi part me 5 lable h to wo
  // part 5 bar nhi aaye ... use select karen 5 lable nikle"): its labels at one
  // location go together, and its tick takes all of them.
  const groups = useMemo(() => {
    const byKey = new Map();
    shown.forEach((p) => {
      const k = `${p.part.id}|${p.location || ""}`;
      if (!byKey.has(k)) byKey.set(k, { key: k, part: p.part, location: p.location, labels: [] });
      byKey.get(k).labels.push(p);
    });
    return [...byKey.values()];
  }, [shown]);
  const allShown = shown.length > 0 && shown.every((p) => sel.has(p.id));
  const groupState = (g) => {
    const n = g.labels.filter((p) => sel.has(p.id)).length;
    return n === 0 ? "none" : n === g.labels.length ? "all" : "some";
  };
  const toggleGroup = (g) => setSel((s) => {
    const n = new Set(s);
    const on = groupState(g) !== "all";
    g.labels.forEach((p) => (on ? n.add(p.id) : n.delete(p.id)));
    return n;
  });
  const toggleShown = () => setSel((s) => {
    const n = new Set(s);
    shown.forEach((p) => (allShown ? n.delete(p.id) : n.add(p.id)));
    return n;
  });
  const chosen = rows.filter((p) => sel.has(p.id));
  const racks = summary.data?.racks || [];
  // The same bin written in two sections is two different shelves (Oct 2026).
  const clash = racks.find((r) => `${r.section_id || ""}|${r.rack}` === pick)?.shared_bins || 0;
  const keyOf = (r) => `${r.section_id || ""}|${r.rack}`;
  const extra = startRack && pick === `${startSection || ""}|${startRack}` && !racks.some((r) => keyOf(r) === pick)
    ? [{ section_id: startSection, rack: startRack, section: "", labels: null, parts: null }] : [];
  if (printing) {
    return (
      <PrintDialog packets={printing} reprint={printing.some((p) => p.print_count)}
        // Recorded: refresh the lists. The print dialog itself stays open
        // while some labels are still to print ("Print the other N"), and is
        // closed by onClose (25 Nov 2026).
        onClose={() => { setPrinting(null); setSel(new Set()); }}
        onDone={() => { onDone?.(); qc.invalidateQueries({ queryKey: ["packets"] }); }} />
    );
  }
  return (
    <Modal open onClose={onClose} size="xl" title={rack ? `Print labels — rack ${rack}` : "Print rack labels"}
      footer={<div className="flex w-full flex-wrap items-center justify-between gap-2">
        <span className="text-[12.5px] text-slate-500">{new Set(chosen.map((p) => p.part.id)).size} part{new Set(chosen.map((p) => p.part.id)).size === 1 ? "" : "s"} · {chosen.length} of {rows.length} label{rows.length === 1 ? "" : "s"} ticked
          {/* Ticks the search hides still print (25 Nov 2026 audit): say so. */}
          {words && chosen.some((p) => !shown.includes(p)) && (
            <span className="ml-1 font-semibold text-amber-700 dark:text-amber-300">
              ({chosen.filter((p) => !shown.includes(p)).length} not shown by the search — they print too)</span>
          )}</span>
        <span className="flex gap-2">
          <button type="button" className="btn-secondary" onClick={onClose}>Close</button>
          <button type="button" className="btn-primary" disabled={!chosen.length} onClick={() => setPrinting(chosen)}>
            <Printer size={15} aria-hidden="true" /> Print {chosen.length || ""} selected
          </button>
        </span>
      </div>}>
      <div className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <select className="input-field py-1.5 text-[13px] sm:w-auto" value={pick} aria-label="Rack"
            onChange={(e) => { setPick(e.target.value); setTyped(""); }}>
            <option value="">Pick a rack…</option>
            {[...extra, ...racks].map((r) => (
              <option key={keyOf(r)} value={keyOf(r)}>
                {r.rack}{r.labels != null ? ` — ${num(r.labels)} label${r.labels === 1 ? "" : "s"}, ${r.parts} part${r.parts === 1 ? "" : "s"}` : ""}{r.sections?.length ? ` (${r.sections.join(", ")})` : r.section ? ` (${r.section})` : ""}
              </option>
            ))}
          </select>
          <label className="inline-flex cursor-pointer items-center gap-1.5 text-[12.5px] text-slate-600 dark:text-slate-300">
            <input type="checkbox" checked={withPrinted} onChange={(e) => setWithPrinted(e.target.checked)} />
            Printed ones too (a reprint asks a reason)
          </label>
          {rack && <SearchBox value={typed} onChange={setTyped} placeholder="Part, description, location…" />}
        </div>
        {rack && clash > 0 && (
          <p className="rounded-lg bg-amber-50 px-3 py-2 text-[12.5px] text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">
            {clash} bin{clash === 1 ? " is" : "s are"} written the same in two sections on this rack — check the section shown on each line.
          </p>
        )}
        {!rack ? (
          <p className="rounded-lg bg-slate-50 px-3 py-6 text-center text-[13px] text-slate-500 dark:bg-navy-950/40">
            {summary.isLoading ? "Loading…" : racks.length
              ? `${num(summary.data.labels)} label${summary.data.labels === 1 ? "" : "s"} ${withPrinted ? "with a QR label" : "waiting to be printed"} on ${racks.length} rack${racks.length === 1 ? "" : "s"} — pick one.`
              : "No label is waiting to be printed."}
          </p>
        ) : list.isError ? <ErrorState title="The labels did not load" message={errText(list.error)} onRetry={() => list.refetch()} /> : (
          <div className="max-h-[55vh] overflow-auto rounded-lg border border-slate-200 dark:border-navy-700">
            <table className="w-full min-w-[720px] text-left text-[12.5px]">
              <thead className="sticky top-0 bg-slate-50 text-[11px] uppercase tracking-wide text-slate-500 dark:bg-navy-900 dark:text-slate-400">
                <tr>
                  <th className="w-10 px-3 py-2"><input type="checkbox" checked={allShown} onChange={toggleShown} disabled={!shown.length}
                    aria-label={allShown ? "Untick all shown" : "Tick all shown"} /></th>
                  <TH>Location</TH><TH>Part</TH><TH right>Labels</TH><TH right>Qty</TH><TH right>Printed</TH>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-navy-800">
                {groups.map((g) => {
                  const st = groupState(g);
                  const qty = g.labels.reduce((s, p) => s + Number(p.qty || 0), 0);
                  const printed = g.labels.filter((p) => p.print_count).length;
                  const first = g.labels[0];
                  return (
                    <tr key={g.key} onClick={() => toggleGroup(g)} className={`cursor-pointer align-middle ${st !== "none" ? "bg-sky-50/70 dark:bg-sky-500/5" : "hover:bg-slate-50 dark:hover:bg-navy-800/40"}`}>
                      <td className="px-3 py-1.5"><input type="checkbox" checked={st === "all"} ref={(el) => { if (el) el.indeterminate = st === "some"; }}
                        onChange={() => toggleGroup(g)} onClick={(e) => e.stopPropagation()} aria-label={`Tick ${g.part.part_no}`} /></td>
                      <td className="whitespace-nowrap px-3 py-1.5 font-semibold">{g.location || "—"}</td>
                      <td className="px-3 py-1.5"><span className="font-mono text-[12px] font-semibold">{g.part.part_no}</span>
                        <span className="ml-2 inline-block max-w-[260px] truncate align-bottom text-[11px] text-slate-400" title={g.part.part_name}>{g.part.part_name}</span>
                        {g.part.section && <span className="ml-2 rounded bg-slate-100 px-1.5 py-px text-[10px] font-semibold text-slate-600 dark:bg-navy-800 dark:text-slate-300">{g.part.section}</span>}</td>
                      <td className="whitespace-nowrap px-3 py-1.5 text-right"><span className="font-semibold tabular">{g.labels.length}</span> <KindTag p={first} /></td>
                      <td className="whitespace-nowrap px-3 py-1.5 text-right tabular">{num(qty)} {first.uom}</td>
                      <td className="whitespace-nowrap px-3 py-1.5 text-right tabular">{printed ? `${printed} of ${g.labels.length}` : <span className="text-amber-600">not yet</span>}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {list.isLoading && <p className="px-3 py-6 text-center text-sm text-slate-400">Loading the labels…</p>}
            {list.data && !rows.length && <p className="px-3 py-6 text-center text-sm text-slate-400">No label {withPrinted ? "" : "waiting to be printed "}on this rack.</p>}
            {list.data && rows.length > 0 && !shown.length && <p className="px-3 py-6 text-center text-sm text-slate-400">No label matches.</p>}
          </div>
        )}
        <p className="text-[12px] text-slate-500 dark:text-slate-400">One line a part: its tick prints all its labels at that location. The box at the top ticks every part shown (search first to narrow it). Printing never adds stock.</p>
      </div>
    </Modal>
  );
}

// ---- a whole rack in one go (14 Nov 2026: "old stoke k lable rack wise 1 saath") ----------------
// Every part of the rack still to label, in location order: count each (or take
// the app's figure), and all are labelled at once - a part with a Pkt Qty in
// its packets (a smaller last one for what is left), any other a label a piece -
// then printed together, rack order.
function labelsFor(row, counted) {
  const c = Number(counted);
  if (!(c > 0)) return null;
  const std = Number(row.part.packet_qty) || 0;
  if (!std && row.part.bulk) return { n: 1, text: `1 label (${num(c)} ${row.part.uom || ""})` };
  if (std) {
    const full = Math.floor(c / std), rest = Math.round((c - full * std) * 100) / 100;
    return { n: full + (rest > 0 ? 1 : 0), text: `${full} × ${num(std)}${rest > 0 ? ` + 1 × ${num(rest)}` : ""}` };
  }
  return { n: Math.floor(c), text: `${Math.floor(c)} piece${Math.floor(c) === 1 ? "" : "s"}` };
}

function RackLabelDialog({ storeCode, section, rack, onClose, onMade }) {
  const q = useQuery({
    queryKey: ["packets", "old-rack", storeCode, section, rack],
    queryFn: () => packetService.oldStockRack({ store_code: storeCode, section_id: section || undefined, rack })
      .then((r) => r.data.data),
  });
  const rows = q.data?.rows || [];
  const [counts, setCounts] = useState({});
  const keyOf = (r) => `${r.part.id}-${r.bin || ""}`;
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState([]);
  const set = (id, v) => setCounts((c) => ({ ...c, [id]: v }));
  // "Same as app" toggles (17 Nov 2026: "check karte to check mark aa jata h but
  // dubara click karte h to uncheck nhi hota"): a second click clears it again.
  const isSame = (r) => counts[keyOf(r)] === String(r.to_label);
  const everySame = rows.length > 0 && rows.every(isSame);
  const allSame = () => setCounts(everySame ? {} : Object.fromEntries(rows.map((r) => [keyOf(r), String(r.to_label)])));
  const sameOne = (r) => set(keyOf(r), isSame(r) ? "" : String(r.to_label));
  // Tick boxes (21 Nov 2026: "isme tick box k liye kaha tha"): a ticked part is
  // labelled at the app's figure (its count can still be typed over); the top
  // box ticks every part shown, and the search narrows what is shown first.
  const [typed, setTyped] = useState("");
  const words = typed.trim().toUpperCase();
  const shown = words ? rows.filter((r) => `${r.part.part_no} ${r.part.part_name || ""} ${r.part.location || ""}`
    .toUpperCase().includes(words)) : rows;
  const isTicked = (r) => Number(counts[keyOf(r)]) > 0;
  const tick = (r) => set(keyOf(r), isTicked(r) ? "" : String(r.to_label));
  const allShownTicked = shown.length > 0 && shown.every(isTicked);
  const tickShown = () => setCounts((c) => {
    const n = { ...c };
    shown.forEach((r) => { n[keyOf(r)] = allShownTicked ? "" : (Number(c[keyOf(r)]) > 0 ? c[keyOf(r)] : String(r.to_label)); });
    return n;
  });
  const planned = rows.map((r) => labelsFor(r, counts[keyOf(r)])).filter(Boolean);
  const total = planned.reduce((s, x) => s + x.n, 0);
  const over = rows.filter((r) => Number(counts[keyOf(r)]) > Number(r.to_label));
  const make = async () => {
    setBusy(true);
    setErrors([]);
    try {
      const items = rows.filter((r) => Number(counts[keyOf(r)]) > 0)
        .map((r) => ({ part_id: r.part.id, counted_qty: Number(counts[keyOf(r)]), bin: r.bin || undefined }));
      const res = await packetService.rackPack(items);
      const out = res.data.data;
      toast.success(res.data.message);
      if (out.errors?.length) setErrors(out.errors);
      onMade(out, Boolean(out.errors?.length));
    } catch (e) {
      toast.error(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal open onClose={onClose} size="xl" title={`Label rack ${rack} — all parts at once`}
      footer={<div className="flex w-full flex-wrap items-center justify-between gap-2">
        <span className="text-[12.5px] text-slate-500">{planned.length} of {rows.length} parts ticked · {total} labels
          {words && rows.some((r) => isTicked(r) && !shown.includes(r)) && (
            <span className="ml-1 font-semibold text-amber-700 dark:text-amber-300">
              ({rows.filter((r) => isTicked(r) && !shown.includes(r)).length} not shown by the search — labelled too)</span>
          )}</span>
        <span className="flex gap-2">
          <button type="button" className="btn-secondary" onClick={onClose}>Close</button>
          <button type="button" className="btn-primary" onClick={make} disabled={busy || !total || over.length > 0}>
            <QrCode size={15} aria-hidden="true" /> {busy ? "Making…" : `Make ${total} labels & print`}
          </button>
        </span>
      </div>}>
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-[12.5px] text-slate-600 dark:text-slate-300">
            Tick the parts to label — a ticked part takes the app's qty, or type the count. Parts with a Pkt Qty go in packets; measured parts (MTR, KG, LTR) get one label for the lot; the rest a label a piece. A part not ticked is not labelled.
          </p>
          <span className="flex flex-wrap items-center gap-2">
            <SearchBox value={typed} onChange={setTyped} placeholder="Part, description, location…" />
            <button type="button" className="btn-secondary py-1 text-[12px]" onClick={allSame} disabled={!rows.length} aria-pressed={everySame}>
              {everySame ? "Clear all" : "All same as app"}</button>
          </span>
        </div>
        {q.isError ? <ErrorState title="The rack did not load" message={errText(q.error)} onRetry={() => q.refetch()} /> : (
          <div className="max-h-[55vh] overflow-auto rounded-lg border border-slate-200 dark:border-navy-700">
            <table className="w-full min-w-[720px] text-left text-[12.5px]">
              <thead className="sticky top-0 bg-slate-50 text-[11px] uppercase tracking-wide text-slate-500 dark:bg-navy-900 dark:text-slate-400">
                <tr>
                  <th className="w-10 px-3 py-2"><input type="checkbox" checked={allShownTicked} onChange={tickShown} disabled={!shown.length}
                    aria-label={allShownTicked ? "Untick all parts shown" : "Tick all parts shown"} /></th>
                  <TH>Location</TH><TH>Part</TH><TH>Type</TH><TH right>Without label</TH><TH>Counted</TH><TH>Labels</TH>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-navy-800">
                {shown.map((r) => {
                  const plan = labelsFor(r, counts[keyOf(r)]);
                  const tooMany = Number(counts[keyOf(r)]) > Number(r.to_label);
                  return (
                    <tr key={`${r.part.id}-${r.bin || ""}`} className={`align-middle ${isTicked(r) ? "bg-sky-50/70 dark:bg-sky-500/5" : ""}`}>
                      <td className="px-3 py-2"><input type="checkbox" checked={isTicked(r)} onChange={() => tick(r)}
                        aria-label={`Tick ${r.part.part_no}`} /></td>
                      <td className="whitespace-nowrap px-3 py-2 font-semibold">{r.part.location || "—"}{r.bin && <BinTag bin={r.bin} />}
                        {r.bin && <div className="text-[10.5px] font-normal text-amber-700 dark:text-amber-300">qty is for both shelves</div>}</td>
                      <td className="px-3 py-2"><div className="font-mono text-[12px] font-semibold">{r.part.part_no}</div>
                        <div className="max-w-[260px] truncate text-[11px] text-slate-400" title={r.part.part_name}>{r.part.part_name}</div></td>
                      <td className="whitespace-nowrap px-3 py-2">{r.part.packet_qty
                        ? <span className="rounded bg-violet-100 px-1.5 py-px text-[10.5px] font-semibold text-violet-800 dark:bg-violet-500/15 dark:text-violet-200">Packet of {num(r.part.packet_qty)}</span>
                        : r.part.bulk
                          ? <span className="rounded bg-amber-100 px-1.5 py-px text-[10.5px] font-semibold text-amber-800 dark:bg-amber-500/15 dark:text-amber-200">Lot · 1 label</span>
                          : <span className="rounded bg-sky-100 px-1.5 py-px text-[10.5px] font-semibold text-sky-800 dark:bg-sky-500/15 dark:text-sky-200">Individual</span>}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right tabular">{num(r.to_label)} {r.part.uom}</td>
                      <td className="px-3 py-2">
                        <span className="flex items-center gap-1.5">
                          <input type="number" min="0" step="any" inputMode="decimal" value={counts[keyOf(r)] ?? ""}
                            onChange={(e) => set(keyOf(r), e.target.value)} aria-label={`Counted ${r.part.part_no}`}
                            className={`input-field w-24 py-1 text-[13px] ${tooMany ? "border-rose-400" : ""}`} />
                          <button type="button" className={`text-[11px] hover:underline ${isSame(r) ? "text-rose-600 dark:text-rose-300" : "text-sky-700 dark:text-sky-300"}`}
                            aria-pressed={isSame(r)} onClick={() => sameOne(r)}>{isSame(r) ? "Clear" : "Same"}</button>
                        </span>
                        {tooMany && <div className="text-[11px] text-rose-600">More than the app has — count again or fix the stock first</div>}
                      </td>
                      <td className="whitespace-nowrap px-3 py-2 text-[12px] text-slate-600 dark:text-slate-300">{plan ? plan.text : "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {q.isLoading && <p className="px-3 py-6 text-center text-sm text-slate-400">Loading the rack…</p>}
            {q.data && !rows.length && <p className="px-3 py-6 text-center text-sm text-slate-400">Nothing left to label on this rack.</p>}
            {q.data && rows.length > 0 && !shown.length && <p className="px-3 py-6 text-center text-sm text-slate-400">No part matches.</p>}
          </div>
        )}
        {errors.length > 0 && (
          <div role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-[12.5px] text-rose-700 dark:bg-rose-500/10 dark:text-rose-300">
            <p className="font-semibold">Not labelled:</p>
            {errors.map((e) => <p key={e.part_id}>{e.part_no}: {e.message}</p>)}
          </div>
        )}
      </div>
    </Modal>
  );
}

// Fresh or rework shelf of a part kept in two places (14 Nov 2026).
function BinTag({ bin }) {
  const rework = bin === "REWORK";
  return (
    <span className={`ml-1.5 inline-block rounded px-1.5 py-px align-middle text-[10px] font-semibold ${rework
      ? "bg-amber-100 text-amber-800 dark:bg-amber-500/15 dark:text-amber-200"
      : "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300"}`}>
      {rework ? "Rework" : "Fresh"}
    </span>
  );
}

// A label's kind at a glance: a packet (many in one) or an individual piece.
function KindTag({ p }) {
  if (p.part?.bulk && p.kind === "UNIT") {
    return <span className="inline-block rounded bg-amber-100 px-1.5 py-px text-[10.5px] font-semibold text-amber-800 dark:bg-amber-500/15 dark:text-amber-200">Lot</span>;
  }
  const unit = p.kind === "UNIT";
  return (
    <span className={`inline-block rounded px-1.5 py-px text-[10.5px] font-semibold ${unit
      ? "bg-sky-100 text-sky-800 dark:bg-sky-500/15 dark:text-sky-200"
      : "bg-violet-100 text-violet-800 dark:bg-violet-500/15 dark:text-violet-200"}`}>
      {unit ? "Individual" : "Packet"}
    </span>
  );
}

// The labels printed and put on the shelf, as Excel / PDF (14 Nov 2026).
// "Issued only" (15 Nov 2026): just the labels that went out; the Issued tab
// passes its dates too.
function PrintedFiles({ storeCode, q, issuedOnly = false, fixed = false, from, to }) {
  const [busy, setBusy] = useState(null);
  const [onlyIssued, setOnlyIssued] = useState(issuedOnly);
  const issued = fixed ? issuedOnly : onlyIssued;
  const get = async (fmt) => {
    setBusy(fmt);
    try {
      await packetService.printedFile({ store_code: storeCode, q: q || undefined, issued: issued ? 1 : undefined,
        from: (issued && from) || undefined, to: (issued && to) || undefined }, fmt);
    } catch (e) {
      toast.error(errText(e));
    } finally {
      setBusy(null);
    }
  };
  return (
    <span className="flex items-center gap-1 text-[12px] text-slate-500 dark:text-slate-400">
      {fixed ? (issuedOnly ? "Issued labels:" : "Printed labels:") : (
        <>
          Printed labels:
          <label className="mr-1 inline-flex cursor-pointer items-center gap-1">
            <input type="checkbox" checked={onlyIssued} onChange={(e) => setOnlyIssued(e.target.checked)} />
            Issued only
          </label>
        </>
      )}
      {["excel", "pdf"].map((f) => (
        <button key={f} type="button" disabled={Boolean(busy)} onClick={() => get(f)}
          className="btn-secondary px-2 py-1 text-[12px]">
          {busy === f ? "…" : f === "excel" ? "Excel" : "PDF"}
        </button>
      ))}
    </span>
  );
}

// ---- Labels & FIFO --------------------------------------------------------------------------------

function PacketsTab({ storeCode }) {
  const canReprint = useCan("spare_packets", "update");
  const canPrint = useCan("spare_packets", "create");
  const canCancel = useCan("spare_packets", "delete");
  const qc = useQueryClient();
  const [status, setStatus] = useState("AVAILABLE");
  const [typed, setTyped] = useState("");
  const q = scanSearch(useDebounced(typed), "code");   // a scanned label: its packet code
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [status, q]);
  const [dialog, setDialog] = useState(null);
  const list = useQuery({
    queryKey: ["packets", "list", storeCode, status, q, page],
    queryFn: () => packetService.packets({ store_code: storeCode, status: status || undefined, q: q || undefined, page, page_size: 50 },
      { silent: true }).then((r) => r.data.data),
    enabled: Boolean(storeCode),
    placeholderData: keepPreviousData,
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["packets"] });
  return (
    <div className="card p-0">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-4 py-3 dark:border-navy-800">
        <div className="flex flex-wrap gap-1">
          {[["AVAILABLE", "On the shelf"], ["QC_PENDING", "Waiting for QC"], ["CANCELLED", "Cancelled"], ["", "All"]].map(([k, label]) => (
            <button key={k} type="button" onClick={() => setStatus(k)} aria-pressed={status === k}
              className={`rounded-full px-3 py-1 text-[12px] font-semibold ${status === k ? "bg-navy-900 text-white dark:bg-white dark:text-navy-900" : "bg-slate-100 text-slate-600 dark:bg-navy-800 dark:text-slate-300"}`}>
              {label}
            </button>
          ))}
        </div>
        <span className="flex flex-wrap items-center gap-2">
          <PrintedFiles storeCode={storeCode} q={q} />
          <SearchBox value={typed} onChange={setTyped} placeholder="Part, packet / supplier code, receipt…" />
        </span>
      </div>
      {list.isError ? <div className="p-4"><ErrorState title="Packets did not load" message={errText(list.error)} onRetry={() => list.refetch()} /></div> : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[960px] text-left text-[12.5px]">
            <thead className="bg-slate-50 text-[11px] uppercase tracking-wide text-slate-500 dark:bg-navy-950/40 dark:text-slate-400">
              <tr><TH>Part</TH><TH>QR label</TH><TH right>Qty</TH><TH>Received</TH><TH>Location</TH><TH>Status</TH><TH right>Labels</TH><TH /></tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-navy-800">
              {(list.data?.rows || []).map((p) => (
                <tr key={p.id} className="align-top text-slate-700 dark:text-slate-200">
                  <PartCell part={p.part} />
                  <td className="px-3 py-2.5"><div className="font-mono text-[12px] font-semibold">{p.code}</div>
                    <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-slate-400"><KindTag p={p} /><span>#{p.seq}</span></div>
                    {p.supplier_code && <div className="max-w-[200px] truncate font-mono text-[11px] text-sky-700 dark:text-sky-300" title={p.supplier_code}>Supplier label: {p.supplier_code}</div>}</td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right font-semibold tabular">{num(p.qty)} {p.uom}</td>
                  <td className="whitespace-nowrap px-3 py-2.5">{fmtDate(p.receipt.received_on)}</td>
                  <td className="px-3 py-2.5">{p.location || "—"}</td>
                  <td className="px-3 py-2.5"><span className={`badge ${STATUS_PILL[p.status]}`}>{STATUS_WORD[p.status] || p.status.toLowerCase()}</span>
                    {p.cancel_reason && <div className="mt-0.5 max-w-[160px] truncate text-[11px] text-slate-400" title={p.cancel_reason}>{p.cancel_reason}</div>}</td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right tabular">{p.print_count ? `${p.print_count}×`
                    : p.supplier_code ? <span className="text-sky-700 dark:text-sky-300">supplier's</span> : <span className="text-amber-600">not printed</span>}</td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right">
                    <div className="flex flex-col items-end gap-1">
                      <button type="button" className="text-[12px] font-semibold text-navy-800 hover:underline dark:text-slate-200" onClick={() => setDialog({ kind: "FIFO", partId: p.part.id })}>
                        <ListOrdered size={12} aria-hidden="true" className="mr-1 inline" />FIFO order
                      </button>
                      {LABELLED.has(p.status) && (p.print_count ? canReprint : canPrint) && (
                        <button type="button" className="text-[12px] font-semibold text-toyotared hover:underline"
                          onClick={() => setDialog({ kind: "PRINT", packets: [p], reprint: Boolean(p.print_count) })}>
                          <Printer size={12} aria-hidden="true" className="mr-1 inline" />{p.print_count ? "Reprint" : "Print"}
                        </button>
                      )}
                      {LABELLED.has(p.status) && canCancel && (
                        <button type="button" className="text-[11px] text-rose-600 hover:underline" onClick={() => setDialog({ kind: "CANCEL", packet: p })}>
                          <XCircle size={11} aria-hidden="true" className="mr-1 inline" />Cancel
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {list.data && list.data.total === 0 && <p className="px-4 py-8 text-center text-sm text-slate-400">{q ? "No packet matches." : "No packet here yet."}</p>}
        </div>
      )}
      <Pager data={list.data} page={page} setPage={setPage} />
      {dialog?.kind === "FIFO" && <FifoDialog partId={dialog.partId} onClose={() => setDialog(null)} />}
      {dialog?.kind === "PRINT" && <PrintDialog packets={dialog.packets} reprint={dialog.reprint} onClose={() => setDialog(null)} onDone={refresh} />}
      {dialog?.kind === "CANCEL" && <CancelDialog packet={dialog.packet} onClose={() => setDialog(null)} onDone={refresh} />}
    </div>
  );
}

function FifoDialog({ partId, onClose }) {
  const fifo = useQuery({
    queryKey: ["packets", "fifo", partId],
    queryFn: () => packetService.fifo(partId, { silent: true }).then((r) => r.data.data),
  });
  const d = fifo.data;
  return (
    <Modal open onClose={onClose} size="xl" title={d ? `${d.part.part_no} — issue order` : "Issue order"}
      footer={<button type="button" className="btn-secondary" onClick={onClose}>Close</button>}>
      {!d ? <p className="text-sm text-slate-400">{fifo.isError ? errText(fifo.error) : "Loading…"}</p> : (
        <div className="space-y-3">
          <div className="grid grid-cols-3 gap-3 rounded-lg bg-slate-50 p-3 text-center dark:bg-navy-950/40">
            {[["In Stock", d.on_hand], ["With label", d.packed_available], ["Without label", d.loose]].map(([l, v]) => (
              <div key={l}><p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{l}</p>
                <p className="text-lg font-bold tabular text-slate-800 dark:text-white">{num(v)} <span className="text-[12px] font-medium text-slate-400">{d.part.uom}</span></p></div>
            ))}
          </div>
          <ol className="divide-y divide-slate-100 rounded-lg border border-slate-200 dark:divide-navy-800 dark:border-navy-700">
            {d.packets.map((p) => (
              <li key={p.id} className={`flex items-center justify-between gap-3 px-3 py-2 ${p.issue_first ? "bg-emerald-50/60 dark:bg-emerald-500/5" : ""}`}>
                <span className="flex min-w-0 items-center gap-3">
                  <span className="w-6 text-right text-[12px] font-bold text-slate-400">{p.rank}</span>
                  <span className="min-w-0"><span className="block font-mono text-[12.5px] font-semibold">{p.code}</span>
                    <span className="block text-[11px] text-slate-400">Received {fmtDate(p.receipt.received_on)}</span></span>
                </span>
                <span className="flex shrink-0 items-center gap-2">
                  <span className="text-[13px] font-semibold tabular">{num(p.qty)} {p.uom}</span>
                  {p.issue_first && <span className="badge bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300">Issue first</span>}
                </span>
              </li>
            ))}
            {d.packets.length === 0 && <li className="px-3 py-6 text-center text-sm text-slate-400">No packet on the shelf.</li>}
          </ol>
          <p className="text-[12px] text-slate-500 dark:text-slate-400">Oldest receipt first. Scanning a newer packet on Scan Part asks for a reason.</p>
        </div>
      )}
    </Modal>
  );
}

// ---- Issued -----------------------------------------------------------------------------------------

function IssuedTab({ storeCode }) {
  const [typed, setTyped] = useState("");
  const q = scanSearch(useDebounced(typed), "code");   // a scanned label: its packet code
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [q, from, to]);
  const list = useQuery({
    queryKey: ["packets", "issued", storeCode, q, from, to, page],
    queryFn: () => packetService.issued({ store_code: storeCode, q: q || undefined, from: from || undefined, to: to || undefined, page, page_size: 50 },
      { silent: true }).then((r) => r.data.data),
    enabled: Boolean(storeCode),
    placeholderData: keepPreviousData,
  });
  return (
    <div className="card p-0">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-4 py-3 dark:border-navy-800">
        <div className="flex flex-wrap items-center gap-2 text-[12px] text-slate-500">
          <input type="date" className="input-field py-1.5 text-[12.5px]" value={from} max={to || undefined} onChange={(e) => setFrom(e.target.value)} aria-label="From date" />
          <span>to</span>
          <input type="date" className="input-field py-1.5 text-[12.5px]" value={to} min={from || undefined} onChange={(e) => setTo(e.target.value)} aria-label="To date" />
        </div>
        <span className="flex flex-wrap items-center gap-2">
          <PrintedFiles storeCode={storeCode} q={q} issuedOnly fixed from={from} to={to} />
          <SearchBox value={typed} onChange={setTyped} placeholder="Part, packet, department, person…" />
        </span>
      </div>
      {list.isError ? <div className="p-4"><ErrorState title="The history did not load" message={errText(list.error)} onRetry={() => list.refetch()} /></div> : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[960px] text-left text-[12.5px]">
            <thead className="bg-slate-50 text-[11px] uppercase tracking-wide text-slate-500 dark:bg-navy-950/40 dark:text-slate-400">
              <tr><TH>Issued</TH><TH>Part</TH><TH>QR label</TH><TH right>Qty</TH><TH>Department · Issued to</TH><TH>Received</TH><TH>FIFO</TH></tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-navy-800">
              {(list.data?.rows || []).map((p) => (
                <tr key={p.id} className="align-top text-slate-700 dark:text-slate-200">
                  <td className="whitespace-nowrap px-3 py-2.5"><div>{fmtStamp(p.issued_at)}</div><div className="text-[11px] text-slate-400">by {p.issued_by}</div></td>
                  <PartCell part={p.part} />
                  <td className="px-3 py-2.5"><div className="font-mono text-[12px]">{p.code}</div><div className="mt-0.5"><KindTag p={p} /></div></td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right font-semibold tabular">{num(p.qty)} {p.uom}</td>
                  <td className="px-3 py-2.5"><div>{p.department}</div><div className="text-[11px] text-slate-400">{p.issued_to}</div></td>
                  <td className="whitespace-nowrap px-3 py-2.5">{fmtDate(p.receipt.received_on)}</td>
                  <td className="px-3 py-2.5">{p.fifo_override_reason
                    ? <span className="text-[12px] text-amber-700" title={p.fifo_override_reason}>Skipped: {p.fifo_override_reason}</span>
                    : <span className="text-[12px] text-emerald-700">In order</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {list.data && list.data.total === 0 && <p className="px-4 py-8 text-center text-sm text-slate-400">No packet issued{q || from || to ? " that matches" : " yet"}.</p>}
        </div>
      )}
      <Pager data={list.data} page={page} setPage={setPage} />
    </div>
  );
}
