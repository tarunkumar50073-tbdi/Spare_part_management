import React, { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { CheckCircle2, Package, Printer } from "lucide-react";
import Modal from "../Modal.jsx";
import { inputCls } from "../scan/forms/flow.js";
import { fmtDate, num } from "../../lib/format.js";
import { barcodeService } from "../../services/barcodeService.js";
import { packetService } from "../../services/packetService.js";
import { printLabels } from "../../utils/barcodeRender.js";
import { LABEL_LIMITS, LABEL_SIZES, isJewel, packetLabelsHtml, tinyQr } from "../../utils/packetLabels.js";
import { defaultTune, labelPng, qrFit, savedTune, saveTune } from "../../utils/labelImage.js";
import { HelperStillPrinting, helperPrint, helperStatus, pickPrinter, savePrinter } from "../../utils/labelHelper.js";

// The Packets & QR Labels dialogs (the store's spec of 27 Oct 2026): verify a
// receipt physically, make its packets / unit labels (or label old stock on the
// shelf, or take the supplier's own box labels), print or reprint them, and
// cancel one made by mistake.
// None of them changes stock — only issuing a packet does (Scan Part).

export const errText = (e) => e?.response?.data?.message || e?.message || "Something went wrong";

function Field({ label, required, hint, children }) {
  return (
    <label className="block">
      <span className="mb-1 block text-[12px] font-semibold text-slate-600 dark:text-slate-300">{label}{required && <span className="text-toyotared"> *</span>}</span>
      {children}
      {hint && <span className="mt-1 block text-[11px] text-slate-400">{hint}</span>}
    </label>
  );
}

function Fact({ label, children }) {
  return (
    <div>
      <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{label}</p>
      <p className="text-[13.5px] font-semibold text-slate-800 dark:text-slate-100">{children}</p>
    </div>
  );
}

function ReceiptFacts({ r }) {
  return (
    <div className="grid grid-cols-2 gap-3 rounded-lg bg-slate-50 p-3 dark:bg-navy-950/40 sm:grid-cols-4">
      <Fact label="Part">{r.part.part_no}</Fact>
      <Fact label="Received">{num(r.qty)} {r.uom}</Fact>
      <Fact label="Received on">{fmtDate(r.received_on)}</Fact>
      <Fact label="GRN No">{r.grn_no || (r.source === "OPENING" ? "Shelf stock" : r.source === "GATE" ? "Not yet in ERP" : "—")}</Fact>
      <Fact label="Gate entry">{r.gate_entry_no || (r.source === "OPENING" ? "—" : "None in ERP")}</Fact>
      <p className="col-span-full -mt-1 truncate text-[12px] text-slate-500" title={r.part.part_name}>{r.part.part_name}</p>
    </div>
  );
}

function Shell({ title, onClose, footer, children, size = "md" }) {
  return (
    <Modal open onClose={onClose} title={title} size={size}
      footer={<div className="flex w-full flex-wrap justify-end gap-2">{footer}</div>}>
      <div className="space-y-4">{children}</div>
    </Modal>
  );
}

// ---- physical verification -------------------------------------------------------------

export function VerifyDialog({ receipt, onClose, onDone }) {
  const [counted, setCounted] = useState(String(receipt.verified_qty ?? receipt.qty));
  const [remarks, setRemarks] = useState(receipt.verify_remarks || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const mismatch = counted !== "" && Number(counted) !== Number(receipt.qty);
  const why = counted === "" || Number.isNaN(Number(counted)) || Number(counted) < 0 ? "Enter the quantity counted"
    : mismatch && !remarks.trim() ? `Counted ${counted} but ${receipt.qty} was received — say why` : null;
  const save = async () => {
    if (why) return;
    setBusy(true);
    setError(null);
    try {
      const r = await packetService.verify(receipt.id, { counted_qty: Number(counted), remarks: remarks.trim() || undefined });
      toast.success(r.data.message);
      onDone(r.data.data);
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Shell title="Physical verification" onClose={onClose}
      footer={<>
        <button type="button" className="btn-secondary" onClick={onClose}>Close</button>
        <button type="button" className="btn-primary" onClick={save} disabled={Boolean(why) || busy}>
          <CheckCircle2 size={15} aria-hidden="true" /> {busy ? "Saving…" : mismatch ? "Save mismatch" : "Verified"}
        </button>
      </>}>
      <ReceiptFacts r={receipt} />
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Quantity counted" required hint={`Received: ${num(receipt.qty)} ${receipt.uom || ""}`}>
          <input type="number" min="0" step="any" inputMode="decimal" className={inputCls(false, "w-full text-lg font-semibold")}
            value={counted} onChange={(e) => setCounted(e.target.value)} autoFocus />
        </Field>
        <Field label="Remarks" required={mismatch} hint={mismatch ? "Needed when the count differs" : "Optional"}>
          <input className={inputCls(false, "w-full")} maxLength={255} value={remarks} onChange={(e) => setRemarks(e.target.value)} />
        </Field>
      </div>
      <p className="text-[12px] text-slate-500 dark:text-slate-400">
        Labels can be made only for what is counted here. Verifying does not change stock — it came in when ERP accepted the GRN.
      </p>
      {(error || (why && counted !== "")) && <p role="alert" className={`rounded-lg px-3 py-2 text-[12.5px] ${error ? "bg-rose-50 text-rose-700" : "bg-slate-50 text-slate-500 dark:bg-navy-950/40"}`}>{error || why}</p>}
    </Shell>
  );
}

// ---- make packets / unit labels ----------------------------------------------------------
//
// For a receipt (`receipt`), or for old stock on the shelf (`old`: a row of the
// Old stock list — the count on the shelf is asked, and it is packed as an
// opening batch). The labels are ours (printed next), or — the store, 27 Oct
// 2026: "supplier k part par agar already qr ya bar code aa rha h to uska hum qr
// label nhi nikalenge" — the supplier's own label already on each box: its code
// is scanned box by box and the box becomes that packet. If the code is the
// same on every box, a box cannot be told apart: the code is mapped to the part
// instead and the stock stays loose (issued by scanning it with a quantity).

function OldFacts({ row }) {
  return (
    <div className="grid grid-cols-2 gap-3 rounded-lg bg-slate-50 p-3 dark:bg-navy-950/40 sm:grid-cols-4">
      <Fact label="Part">{row.part.part_no}</Fact>
      <Fact label="Location">{row.part.location || "—"}</Fact>
      <Fact label="In Stock">{num(row.on_hand)} {row.part.uom}</Fact>
      <Fact label="Without a label">{num(row.to_label)} {row.part.uom}</Fact>
      <p className="col-span-full -mt-1 truncate text-[12px] text-slate-500" title={row.part.part_name}>{row.part.part_name}</p>
    </div>
  );
}

function Choice({ options, value, onChange }) {
  return (
    <div className="grid grid-cols-2 gap-2">
      {options.map(([k, title, sub]) => (
        <button key={k} type="button" onClick={() => onChange(k)} aria-pressed={value === k}
          className={`rounded-xl border-2 p-3 text-left transition ${value === k ? "border-toyotared bg-toyotared/5" : "border-slate-200 hover:border-slate-300 dark:border-navy-700"}`}>
          <span className="block text-[14px] font-bold text-slate-800 dark:text-white">{title}</span>
          <span className="block text-[12px] text-slate-500">{sub}</span>
        </button>
      ))}
    </div>
  );
}

// The supplier's code read off each box, one per packet, checked as it is scanned.
function BoxCodes({ partId, need, boxes, setBoxes, onSame }) {
  const [typed, setTyped] = useState("");
  const [note, setNote] = useState(null);
  const [checking, setChecking] = useState(false);
  const add = async () => {
    const code = typed.trim();
    if (!code || checking) return;
    setNote(null);
    if (boxes.includes(code)) {
      setNote({ same: true, code, text: `Box ${boxes.indexOf(code) + 1} has this same code — the supplier's code is the same on every box, so a box cannot be told apart.` });
      setTyped("");
      return;
    }
    setChecking(true);
    try {
      const r = (await packetService.boxCode(partId, code, { silent: true })).data.data;
      if (r.ok) setBoxes([...boxes, code]);
      else setNote({ same: r.same, code, text: r.message, fields: r.fields });
    } catch (e) {
      setNote({ text: errText(e) });
    } finally {
      setChecking(false);
      setTyped("");
    }
  };
  return (
    <div className="space-y-2 rounded-xl border border-slate-200 p-3 dark:border-navy-700">
      <Field label={`Scan the supplier's code on each box (${boxes.length} of ${need ?? "—"})`} required
        hint="Gun or keyboard: scan, then Enter. One box = one packet, in order.">
        <input className={inputCls(false, "w-full font-mono")} value={typed} onChange={(e) => setTyped(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(); } }}
          disabled={need != null && boxes.length >= need} placeholder={checking ? "Checking…" : "Scan box code"} autoFocus />
      </Field>
      {boxes.length > 0 && (
        <ol className="max-h-40 divide-y divide-slate-100 overflow-y-auto rounded-lg border border-slate-100 text-[12.5px] dark:divide-navy-800 dark:border-navy-800">
          {boxes.map((c, i) => (
            <li key={c} className="flex items-center justify-between gap-2 px-2.5 py-1.5">
              <span className="min-w-0 truncate"><b className="mr-2 text-slate-400">Box {i + 1}</b><span className="font-mono">{c}</span></span>
              <button type="button" className="shrink-0 text-[11px] text-rose-600 hover:underline" onClick={() => setBoxes(boxes.filter((x) => x !== c))}>Remove</button>
            </li>
          ))}
        </ol>
      )}
      {need != null && boxes.length > need && <p className="text-[12px] text-amber-700">{boxes.length - need} more code{boxes.length - need === 1 ? "" : "s"} than packets — remove the extra.</p>}
      {note && (
        <div role="alert" className="rounded-lg bg-amber-50 px-3 py-2 text-[12.5px] text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">
          <p>{note.text}</p>
          {note.same && (
            <button type="button" className="mt-1.5 font-semibold text-toyotared hover:underline" onClick={() => onSame(note.code, note.fields)}>
              Same code on every box — map it to the part and keep the stock loose →
            </button>
          )}
        </div>
      )}
      <button type="button" className="text-[12px] text-slate-500 hover:underline" onClick={() => onSame(null)}>
        The code is the same on every box
      </button>
    </div>
  );
}

// The supplier's code is the same on every box: map it to the part (its item
// code picked out of a QR of several fields); the stock stays loose.
function KeepLoose({ part, receiptId, first, onBack, onDone }) {
  const [typed, setTyped] = useState(first?.code || "");
  const [fields, setFields] = useState(first?.fields || null);
  const [pick, setPick] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const code = typed.trim();
  const several = (fields || []).length > 1;
  const save = async () => {
    if (!code) return;
    setBusy(true);
    setError(null);
    try {
      const r = await packetService.keepLoose(part.id, { code, map_code: pick || undefined, receipt_id: receiptId });
      toast.success(r.data.message);
      onDone(r.data.data);
    } catch (e) {
      const errs = e?.response?.data?.errors;
      if (errs?.fields) setFields(errs.fields);
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-3 rounded-xl border-2 border-amber-300 bg-amber-50/40 p-3 dark:border-amber-500/40 dark:bg-amber-500/5">
      <p className="text-[13px] font-semibold text-slate-800 dark:text-white">Same supplier code on every box</p>
      <p className="text-[12px] text-slate-600 dark:text-slate-300">
        The code is mapped to {part.part_no}, so scanning it on Scan Part names the part. No label is made and the stock stays loose —
        it is issued by scanning the code and entering the quantity (no FIFO between the boxes).
      </p>
      <Field label="Supplier's code" required>
        <input className={inputCls(false, "w-full font-mono")} value={typed} autoFocus={!first}
          onChange={(e) => { setTyped(e.target.value); setFields(null); setPick(""); }} placeholder="Scan one box" />
      </Field>
      {several && (
        <div>
          <p className="mb-1 text-[12px] font-semibold text-slate-600 dark:text-slate-300">Which part of the code is the item code? <span className="font-normal text-slate-400">(lot / qty change box to box)</span></p>
          <div className="flex flex-wrap gap-1.5">
            {fields.map((f) => (
              <button key={f} type="button" onClick={() => setPick(f)} aria-pressed={pick === f}
                className={`rounded-full border px-2.5 py-1 font-mono text-[12px] ${pick === f ? "border-toyotared bg-toyotared/10 text-toyotared" : "border-slate-200 text-slate-600 dark:border-navy-700 dark:text-slate-300"}`}>
                {f}
              </button>
            ))}
          </div>
        </div>
      )}
      {error && <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-[12.5px] text-rose-700">{error}</p>}
      <div className="flex flex-wrap justify-end gap-2">
        <button type="button" className="btn-secondary py-1.5 text-[12.5px]" onClick={onBack}>Back</button>
        <button type="button" className="btn-primary py-1.5 text-[12.5px]" onClick={save} disabled={!code || (several && !pick) || busy}>
          {busy ? "Mapping…" : "Map code, keep stock loose"}
        </button>
      </div>
    </div>
  );
}

export function MakeLabelsDialog({ receipt, old, onClose, onMade, onKeptLoose }) {
  const part = receipt ? receipt.part : old.part;
  const unit = (receipt ? receipt.uom : old.part.uom) || "";
  // The part's Pkt Qty (Part Master, 13 Nov 2026): our packets always hold it;
  // a part without one is not packed — labelled piece by piece, or by the
  // supplier's own boxes.
  const std = Number(part.packet_qty) || 0;
  const [kind, setKind] = useState(std ? "PACKET" : "UNIT");
  const [size, setSize] = useState("");
  const [count, setCount] = useState("");
  const [counted, setCounted] = useState("");
  const [lastSmaller, setLastSmaller] = useState(false);
  const [labels, setLabels] = useState("OURS");          // OURS | SUPPLIER
  const [boxes, setBoxes] = useState([]);
  const [same, setSame] = useState(null);               // { code, fields } while mapping a same-on-every-box code
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const supplierBoxes = labels === "SUPPLIER";
  const perPacket = supplierBoxes ? Number(size) || 0 : std;
  const args = useMemo(() => ({
    kind, packet_qty: kind === "PACKET" ? perPacket || undefined : undefined,
    last_smaller: kind === "PACKET" && lastSmaller,
    supplier: supplierBoxes || undefined,
    ...(receipt ? { count: count === "" ? undefined : Number(count) } : { counted_qty: Number(counted) || undefined }),
  }), [kind, perPacket, supplierBoxes, count, counted, lastSmaller, receipt]);
  const ready = (kind === "UNIT" || perPacket > 0) && (Boolean(receipt) || Number(counted) > 0);
  const [asked, setAsked] = useState(args);
  useEffect(() => { const t = setTimeout(() => setAsked(args), 300); return () => clearTimeout(t); }, [args]);
  const plan = useQuery({
    queryKey: ["packets", "plan", receipt ? `r${receipt.id}` : `p${part.id}`, asked],
    queryFn: () => (receipt ? packetService.plan(receipt.id, asked, { silent: true })
      : packetService.oldStockPlan(part.id, asked, { silent: true })).then((r) => r.data.data),
    enabled: ready && (Boolean(receipt) || Number(asked.counted_qty) > 0),
    retry: false,
  });
  const p = plan.data;
  const supplier = labels === "SUPPLIER";
  // How a label will print, before any is made (28 Oct 2026: "lable printing
  // me preview ka option bhi hona chahiye"): a sample code — each real label
  // gets its own — at the size picked here, which the print step keeps.
  const ls = useLabelSize();
  // The labels' code as it will be made: TB + YYYYMMDD + Part No. — the
  // receipt's date, or today for old stock; every label of it the same (no
  // label number since 14 Nov 2026).
  const sampleCode = useMemo(() => {
    const d = receipt?.received_on ? new Date(`${receipt.received_on}T00:00:00`) : new Date();
    const dd = String(d.getDate()).padStart(2, "0"), mm = String(d.getMonth() + 1).padStart(2, "0");
    return `TB${d.getFullYear()}${mm}${dd}${String(part.part_no || "").toUpperCase().replace(/[^A-Z0-9]/g, "")}`;
  }, [receipt, part.part_no]);
  const sample = useMemo(() => packetLabelsHtml([{
    code: sampleCode, kind, uom: unit, location: part.location, part,
    qr: tinyQr({ code: sampleCode, part }),
  }], { size: ls.size }), [kind, unit, part, sampleCode, ls.size.w, ls.size.h]); // eslint-disable-line react-hooks/exhaustive-deps
  const boxesOk = !supplier || (p && boxes.length === p.count);
  const make = async () => {
    setBusy(true);
    setError(null);
    try {
      const { supplier: _s, ...rest } = args;
      const body = { ...rest, supplier_codes: supplier ? boxes : undefined, bin: old?.bin || undefined };
      const r = await (receipt ? packetService.pack(receipt.id, body) : packetService.oldStockPack(part.id, body));
      toast.success(r.data.message);
      onMade(r.data.data);
    } catch (e) {
      const errs = e?.response?.data?.errors;
      if (errs?.code === "SAME_CODE") setSame({ code: errs.scanned, fields: errs.fields });
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  };
  const short = !receipt && Number(counted) > 0 && Number(counted) < Number(old.to_label);
  return (
    <Shell title={receipt ? "Make QR labels" : old?.bin === "REWORK" ? "Label old stock — rework shelf" : old?.bin ? "Label old stock — fresh shelf" : "Label old stock"} onClose={onClose} size="xl"
      footer={<>
        <button type="button" className="btn-secondary" onClick={onClose}>Close</button>
        {!same && (
          <button type="button" className="btn-primary" onClick={make} disabled={!ready || !p || plan.isError || !boxesOk || busy}>
            <Package size={15} aria-hidden="true" /> {busy ? "Making…" : !p ? "Make labels"
              : supplier ? `Make ${p.count} packet${p.count === 1 ? "" : "s"} — no printing`
                : `Make ${p.count} label${p.count === 1 ? "" : "s"}`}
          </button>
        )}
      </>}>
      {receipt ? <ReceiptFacts r={receipt} /> : <OldFacts row={old} />}
      {!receipt && (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label={old.bin ? `Counted on the ${old.bin === "REWORK" ? "rework" : "fresh"} shelf (${part.location && old.bin !== "REWORK" ? part.location : part.rework_location || part.location || "—"})` : "Counted on the shelf"} required
            hint={old.bin
              ? `The app has ${num(old.to_label)} ${unit} without a label on BOTH shelves together — count only this shelf.${old.bin === "REWORK" ? " Its labels end in -RW." : ""}`
              : `The app has ${num(old.to_label)} ${unit} without a label`}>
            <span className="flex gap-2">
              <input type="number" min="0" step="any" inputMode="decimal" className={inputCls(false, "w-full text-lg font-semibold")}
                value={counted} onChange={(e) => setCounted(e.target.value)} autoFocus placeholder="Count it" />
              <button type="button" className="btn-secondary shrink-0 px-2.5 text-[12px]" aria-pressed={counted === String(old.to_label)}
                onClick={() => setCounted(counted === String(old.to_label) ? "" : String(old.to_label))}>
                {counted === String(old.to_label) ? "Clear" : "Same as app"}</button>
            </span>
          </Field>
          {short && (
            <p className="self-end rounded-lg bg-amber-50 px-3 py-2 text-[12px] text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">
              {num(Number(old.to_label) - Number(counted))} {unit} stays without a label. If the shelf really holds less than the app, put the stock right (stock count).
            </p>
          )}
        </div>
      )}
      <Choice value={kind} onChange={setKind} options={[
        ["PACKET", "Small parts packet", "Nuts, bolts, washers … many in one packet, one QR"],
        part.bulk
          ? ["UNIT", "One label for the lot", `Measured in ${unit || "metres / kilos"}: one QR for all of it, issued by qty`]
          : ["UNIT", "Individual part", "Each piece its own QR"]]} />
      <div className="grid gap-3 sm:grid-cols-3">
        {kind === "PACKET" && supplierBoxes && (
          <Field label="Quantity per box" required hint="As the supplier packed it">
            <input type="number" min="0" step="any" inputMode="decimal" className={inputCls(false, "w-full text-lg font-semibold")}
              value={size} onChange={(e) => setSize(e.target.value)} autoFocus={Boolean(receipt)} placeholder="e.g. 20" />
          </Field>
        )}
        {kind === "PACKET" && !supplierBoxes && (
          <Field label="Quantity per packet" hint={std ? "Pkt Qty from Part Master — change it there" : undefined}>
            {std ? (
              <p className="flex min-h-[46px] items-center rounded-lg border border-slate-200 bg-slate-50 px-3 text-lg font-semibold text-slate-800 dark:border-navy-700 dark:bg-navy-800/60 dark:text-white">
                {num(std)} <span className="ml-1.5 text-[13px] font-medium text-slate-500">{unit}</span>
              </p>
            ) : (
              <p role="alert" className="rounded-lg bg-amber-50 px-3 py-2 text-[12.5px] text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">
                {part.part_no} has no Pkt Qty in Part Master, so it is not packed. Set its Pkt Qty there, or pick Individual part.
              </p>
            )}
          </Field>
        )}
        {receipt && (
          <Field label={kind === "PACKET" ? "Number of packets" : "Number of labels"} hint="Blank = all that fit">
            <input type="number" min="1" step="1" inputMode="numeric" className={inputCls(false, "w-full")}
              value={count} onChange={(e) => setCount(e.target.value)} placeholder={p ? String(p.count - (p.last_qty ? 1 : 0)) : ""} />
          </Field>
        )}
        {kind === "PACKET" && (
          <label className="flex items-center gap-2 self-end pb-2 text-[13px] text-slate-600 dark:text-slate-300">
            <input type="checkbox" checked={lastSmaller} onChange={(e) => setLastSmaller(e.target.checked)} />
            Make a smaller last packet of what is left
          </label>
        )}
      </div>
      <div className="grid grid-cols-2 gap-3 rounded-xl border border-slate-200 p-3 dark:border-navy-700 sm:grid-cols-4">
        <Fact label={receipt ? "Left to pack" : "Counted"}>{p ? `${num(p.packable)} ${unit}` : receipt ? `${num(receipt.to_pack)} ${unit}` : "—"}</Fact>
        <Fact label={kind === "PACKET" ? "Packets" : "Labels"}>{p ? `${p.count}${p.last_qty ? ` (last of ${num(p.last_qty)})` : ""}` : "—"}</Fact>
        <Fact label="Packed now">{p ? `${num(p.total)} ${unit}` : "—"}</Fact>
        <Fact label="Stays without label">{p ? `${num(p.loose_after)} ${unit}` : "—"}</Fact>
      </div>
      <Choice value={labels} onChange={(v) => { setLabels(v); setSame(null); }} options={[
        ["OURS", "Print our QR labels", "One label per packet, printed next"],
        ["SUPPLIER", "Supplier's label is on the box", "No printing — scan each box's own QR code"]]} />
      {!supplier && (
        <div className="space-y-2 rounded-xl border border-slate-200 p-3 dark:border-navy-700">
          <p className="text-[12px] font-bold uppercase tracking-wider text-slate-400">Label preview</p>
          <LabelSizePicker ls={ls} />
          <LabelPreview html={sample} size={ls.size} sizeOk={ls.sizeOk} />
          <p className="text-[11.5px] text-slate-500 dark:text-slate-400">
            A sample — each label gets its own QR code. The size picked here is the one the print step uses.
          </p>
        </div>
      )}
      {supplier && (same ? (
        <KeepLoose part={part} receiptId={receipt?.id} first={same.code ? same : null} onBack={() => setSame(null)}
          onDone={(out) => onKeptLoose?.(out)} />
      ) : (
        <BoxCodes partId={part.id} need={p ? p.count : null} boxes={boxes} setBoxes={setBoxes}
          onSame={(code, fields) => setSame({ code, fields })} />
      ))}
      {plan.isError && ready && <p role="alert" className="rounded-lg bg-amber-50 px-3 py-2 text-[12.5px] text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">{errText(plan.error)}</p>}
      {error && !same && <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-[12.5px] text-rose-700">{error}</p>}
      <p className="text-[12px] text-slate-500 dark:text-slate-400">
        {supplier ? "Each box scans as its own packet — oldest first, issued whole, once." : "Each label gets its own QR code."} Making labels never changes stock.
      </p>
    </Shell>
  );
}

// ---- print / reprint -----------------------------------------------------------------------

// The label size picked last on this terminal: a preset key, "PRINTER" (the
// label printer's own size) or "CUSTOM" with its mm (28 Oct 2026: "size chote
// part and bade part k according adjustable hona chahiye a4 paper par nhi
// nikalenge" — labels go on the label printer only, never an A4 sheet). Picked
// on the make-labels dialog's preview or the print dialog, the same either way.
// v2 (5 Nov 2026): the default became the store's 25 x 15 roll ("default kar
// de jo abhi test kiya tha"), so a size remembered from before starts there.
// v3 (13 Nov 2026): the default became the polyester 20 x 20 roll ("ye setting
// default kar de"); every PC starts on it again, and can still pick another.
const SIZE_KEY = "dx_packet_label_size_v3";
const DEFAULT_SIZE = { key: "P20" };
// What every size prints since 13 Nov 2026 (utils/packetLabels.js): the QR and its code only.
const TINY_LINES = "QR and the TB code only (the QR carries the code and the model no.)";
const JEWEL_LINES = "ring tag: the QR (the code) on both flaps, Part No., date code and location beside each";

function savedSize() {
  try { return JSON.parse(localStorage.getItem(SIZE_KEY)) || DEFAULT_SIZE; } catch { return DEFAULT_SIZE; }
}

function useLabelSize() {
  const [choice, setChoice] = useState(savedSize);
  const config = useQuery({
    queryKey: ["barcode", "label-config"],
    queryFn: () => barcodeService.labelConfig().then((r) => r.data.data),
    staleTime: 5 * 60 * 1000,
  });
  const printerSize = { w: Number(config.data?.width_mm) || 100, h: Number(config.data?.height_mm) || 50 };
  const size = choice.key === "CUSTOM" ? { w: Number(choice.w) || 0, h: Number(choice.h) || 0 }
    : choice.key === "PRINTER" ? printerSize : (LABEL_SIZES.find((x) => x.key === choice.key) || printerSize);
  const sizeOk = size.w >= LABEL_LIMITS.minW && size.w <= LABEL_LIMITS.maxW
    && size.h >= LABEL_LIMITS.minH && size.h <= LABEL_LIMITS.maxH;
  const pick = (next) => {
    setChoice(next);
    try { localStorage.setItem(SIZE_KEY, JSON.stringify(next)); } catch { /* remembered for this visit only */ }
  };
  return { choice, pick, size, sizeOk, printerSize };
}

function LabelSizePicker({ ls }) {
  const { choice, pick, size, sizeOk, printerSize } = ls;
  return (
    <div>
      <p className="mb-1.5 text-[12px] font-semibold text-slate-600 dark:text-slate-300">Label size — on the label printer</p>
      <div role="group" aria-label="Label size" className="flex flex-wrap items-center gap-2">
        {[{ key: "PRINTER", label: "Printer size", ...printerSize }, ...LABEL_SIZES, { key: "CUSTOM", label: "Custom" }].map((o) => {
          const on = choice.key === o.key;
          return (
            <button key={o.key} type="button" aria-pressed={on}
              onClick={() => pick(o.key === "CUSTOM" ? { key: "CUSTOM", w: choice.w || size.w, h: choice.h || size.h } : { key: o.key })}
              className={`rounded-lg border px-3 py-1.5 text-[13px] font-semibold ${on ? "border-toyotared bg-toyotared/5 text-toyotared" : "border-slate-200 text-slate-600 dark:border-navy-700 dark:text-slate-300"}`}>
              {o.label}{o.w ? <span className="ml-1 font-normal opacity-80">{o.w} × {o.h} mm</span> : null}
            </button>
          );
        })}
      </div>
      {choice.key === "CUSTOM" && (
        <div className="mt-2 flex flex-wrap items-end gap-2">
          <Field label="Width (mm)" hint={`${LABEL_LIMITS.minW} to ${LABEL_LIMITS.maxW}`}>
            <input type="number" inputMode="numeric" className={inputCls(false, "w-28")} value={choice.w ?? ""}
              onChange={(e) => pick({ ...choice, w: e.target.value })} />
          </Field>
          <Field label="Height (mm)" hint={`${LABEL_LIMITS.minH} to ${LABEL_LIMITS.maxH}`}>
            <input type="number" inputMode="numeric" className={inputCls(false, "w-28")} value={choice.h ?? ""}
              onChange={(e) => pick({ ...choice, h: e.target.value })} />
          </Field>
        </div>
      )}
      <p className="mt-1.5 text-[12px] text-slate-500 dark:text-slate-400">
        {sizeOk ? `${size.w} × ${size.h} mm — ${isJewel(size.w, size.h) ? JEWEL_LINES : TINY_LINES}. Set the same size on the label printer.`
          : `Size must be ${LABEL_LIMITS.minW}–${LABEL_LIMITS.maxW} mm wide and ${LABEL_LIMITS.minH}–${LABEL_LIMITS.maxH} mm high.`}
      </p>
      {/* Labels print through this PC's browser, to the printer plugged into
          THIS PC (USB) once its Windows driver is installed — any PC the app
          is opened on (the store, 5 Nov 2026: "kisi pc par ye app chalu to usb
          port se connected printer se print nikale"). The size is remembered
          per PC. */}
      {sizeOk && (
        <p className="mt-1 text-[12px] text-slate-500 dark:text-slate-400">
          In the print window: <b>Printer</b> = the label printer on this PC (e.g. GoDEX G530) · <b>Paper size</b> = {size.w} × {size.h} mm · <b>Margins</b> = None · <b>Scale</b> = 100% · Headers and footers off.
        </p>
      )}
    </div>
  );
}

// One label as it will print, at the picked size.
function LabelPreview({ html, size, sizeOk }) {
  return (
    <div className="overflow-hidden rounded-lg border border-slate-200 bg-slate-100 dark:border-navy-700">
      <iframe title="Label preview" srcDoc={html} className="w-full bg-white"
        style={{ height: `${Math.min(420, Math.round((sizeOk ? size.h : 50) * 3.78) + 24)}px` }} />
    </div>
  );
}

// Fine-tuning of one label size on this PC (5 Nov 2026: "parametrs adjust k
// sath ok h ... brightness left right etc"): where the label sits and how big
// the QR and text are. Darkness is the printer's own setting (its driver).
// The QR size steps one printer dot a square at a time (10 Nov 2026: squares
// of whole dots read; 2-3 dot ones smudged and the gun could not read them).
function TuneControls({ tune, setTune, size, packet }) {
  const fit = useMemo(() => qrFit(packet, size, tune), [packet, size.w, size.h, tune]); // eslint-disable-line react-hooks/exhaustive-deps
  const r1 = (v) => Math.round(v * 10) / 10;
  const step = (label, value, unit, onMinus, onPlus, minusText, plusText) => (
    <div className="flex items-center justify-between gap-2 rounded-lg border border-slate-200 px-2.5 py-1.5 dark:border-navy-700">
      <span className="text-[12px] font-semibold text-slate-600 dark:text-slate-300">{label}</span>
      <span className="flex items-center gap-1">
        <button type="button" className="btn-secondary px-2 py-0.5 text-[12px]" onClick={onMinus}>{minusText}</button>
        <span className="w-14 text-center text-[12px] tabular text-slate-700 dark:text-slate-200">{value}{unit}</span>
        <button type="button" className="btn-secondary px-2 py-0.5 text-[12px]" onClick={onPlus}>{plusText}</button>
      </span>
    </div>
  );
  return (
    <div>
      <div className="mb-1.5 flex items-center justify-between">
        <p className="text-[12px] font-semibold text-slate-600 dark:text-slate-300">Adjust for this PC's printer — {size.w} × {size.h} mm</p>
        <button type="button" className="text-[12px] font-semibold text-toyotared hover:underline" onClick={() => setTune(defaultTune(size))}>Reset</button>
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        {step("Left / Right", `${tune.dx > 0 ? "+" : ""}${r1(tune.dx)}`, " mm",
          () => setTune({ ...tune, dx: r1(tune.dx - 0.5) }), () => setTune({ ...tune, dx: r1(tune.dx + 0.5) }), "◀ Left", "Right ▶")}
        {step("Up / Down", `${tune.dy > 0 ? "+" : ""}${r1(tune.dy)}`, " mm",
          () => setTune({ ...tune, dy: r1(tune.dy - 0.5) }), () => setTune({ ...tune, dy: r1(tune.dy + 0.5) }), "▲ Up", "Down ▼")}
        {step("QR size", r1(fit.side), " mm",
          () => setTune({ ...tune, mod: Math.max(3, fit.dots - 1) }), () => setTune({ ...tune, mod: Math.min(fit.most, fit.dots + 1) }), "− Smaller", "Bigger +")}
        {step("Text size", Math.round(tune.text), "%",
          () => setTune({ ...tune, text: Math.max(50, tune.text - 5) }), () => setTune({ ...tune, text: Math.min(200, tune.text + 5) }), "− Smaller", "Bigger +")}
        {/* The jewellery tag: each flap on its own and the QR-text space (8 Dec 2026). */}
        {isJewel(size.w, size.h) && <>
          {step("Left flap (QR + text)", `${(tune.lx || 0) > 0 ? "+" : ""}${r1(tune.lx || 0)}`, " mm",
            () => setTune({ ...tune, lx: r1((tune.lx || 0) - 0.5) }), () => setTune({ ...tune, lx: r1((tune.lx || 0) + 0.5) }), "◀ Left", "Right ▶")}
          {step("Right flap (QR + text)", `${(tune.rx || 0) > 0 ? "+" : ""}${r1(tune.rx || 0)}`, " mm",
            () => setTune({ ...tune, rx: r1((tune.rx || 0) - 0.5) }), () => setTune({ ...tune, rx: r1((tune.rx || 0) + 0.5) }), "◀ Left", "Right ▶")}
          {[["L", "Left"], ["R", "Right"]].map(([k, name]) => {
            const g = tune[`gap${k}`] ?? tune.gap ?? 0.4, t = tune[`text${k}`] ?? 100;
            return (
              <React.Fragment key={k}>
                {step(`${name} space QR ↔ text`, r1(g), " mm",
                  () => setTune({ ...tune, [`gap${k}`]: Math.max(0, r1(g - 0.2)) }),
                  () => setTune({ ...tune, [`gap${k}`]: Math.min(6, r1(g + 0.2)) }), "− Less", "More +")}
                {step(`${name} text size`, Math.round(t), "%",
                  () => setTune({ ...tune, [`text${k}`]: Math.max(50, t - 5) }),
                  () => setTune({ ...tune, [`text${k}`]: Math.min(200, t + 5) }), "− Smaller", "Bigger +")}
              </React.Fragment>
            );
          })}
        </>}
      </div>
      <p className="mt-1 text-[11.5px] text-slate-400">Saved on this PC for this label size. Print darker / lighter: the printer's own Darkness setting (its driver).</p>
    </div>
  );
}

// The label helper and the print record each take at most 500 labels a call
// (21 Nov 2026: 2,083 labels of rack R6 -> "send 1 to 500 labels"): a big
// batch goes in parts of CHUNK, one after the other.
const CHUNK = 400;
const chunks = (list) => Array.from({ length: Math.ceil(list.length / CHUNK) }, (_, i) => list.slice(i * CHUNK, (i + 1) * CHUNK));

export function PrintDialog({ packets, reprint = false, onClose, onDone }) {
  const ls = useLabelSize();
  const { size, sizeOk } = ls;
  const [reason, setReason] = useState("");
  const [step, setStep] = useState("SETUP");             // SETUP -> ASK (did it print?)
  const [busy, setBusy] = useState(false);
  const [printing, setPrinting] = useState(false);
  const [sent, setSent] = useState(0);            // labels handed to the printer so far
  // Labels already recorded as printed, from the start of the batch (25 Nov
  // 2026 audit): a retry after a part failed carries on from here - the
  // printer never gets the done ones again and the record never sends a
  // recorded one twice (the server refuses it, and the rest could then never
  // be recorded).
  const [recorded, setRecorded] = useState(0);
  const left = packets.length - recorded;
  // The DX label helper on this PC prints straight to the label printer (no
  // print window); without it the browser's print window opens as before.
  const helper = useQuery({ queryKey: ["label-helper"], queryFn: helperStatus, retry: 1, staleTime: 30000, refetchOnMount: "always" });
  const direct = Boolean(helper.data);
  const [printer, setPrinter] = useState("");
  useEffect(() => {
    if (helper.data && !printer) setPrinter(pickPrinter(helper.data));
  }, [helper.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const [tune, setTuneState] = useState(() => savedTune(size));
  useEffect(() => { setTuneState(savedTune(size)); }, [size.w, size.h]); // eslint-disable-line react-hooks/exhaustive-deps
  const setTune = (next) => { setTuneState(next); saveTune(size, next); };
  const html = useMemo(() => packetLabelsHtml(packets, { size }), [packets, size.w, size.h]); // eslint-disable-line react-hooks/exhaustive-deps
  const preview = useMemo(() => packetLabelsHtml(packets.slice(0, 1), { size }), [packets, size.w, size.h]); // eslint-disable-line react-hooks/exhaustive-deps
  const picture = useMemo(() => (direct && sizeOk ? labelPng(packets[0], size, tune) : null),
    [direct, sizeOk, packets, size.w, size.h, tune]); // eslint-disable-line react-hooks/exhaustive-deps
  const print = async () => {
    if ((reprint && !reason.trim()) || !sizeOk) return;
    if (direct && printer) {
      setPrinting(true);
      setSent(recorded);
      let done = recorded;
      let busyPrinter = false;
      try {
        for (const part of chunks(packets.slice(recorded))) {
          const images = part.map((p) => labelPng(p, size, tune));
          try {
            await helperPrint({ printer, w: size.w, h: size.h, images, title: `DX Store ${part.length} label(s)` });
          } catch (e) {
            // Sent, but the printer has not finished yet: the next part waits its turn.
            if (!(e instanceof HelperStillPrinting)) throw e;
            busyPrinter = true;
          }
          done += part.length;
          setSent(done);
        }
        savePrinter(printer);
        if (busyPrinter) toast("Labels are still printing — confirm once they are all out.", { icon: "🖨️", duration: 8000 });
        setStep("ASK");
      } catch (e) {
        if (done > recorded) {
          // Part of the batch went out: ask about those only.
          savePrinter(printer);
          toast.error(`${e.message || "Could not print"} — ${done - recorded} of ${left} labels were sent`, { duration: 10000 });
          setStep("ASK");
        } else {
          toast.error(e.message || "Could not print");
        }
      } finally {
        setPrinting(false);
      }
      return;
    }
    printLabels(recorded > 0 ? packetLabelsHtml(packets.slice(recorded), { size }) : html);
    setStep("ASK");
  };
  const doneIds = useRef(new Set());
  const record = async () => {
    setBusy(true);
    try {
      // Only what was handed to the printer (all of it, or the parts sent
      // before a failure), recorded in parts too.
      const upto = direct ? sent : packets.length;
      let at = recorded;
      for (const part of chunks(packets.slice(recorded, upto))) {
        // A batch with printed labels in it is a reprint, but its labels never
        // printed before are recorded as a first print (25 Nov 2026 audit).
        // Labels already recorded by an earlier try of this batch are not sent
        // again: the server refuses a second first-print, and the rest could
        // then never be recorded (27 Nov 2026 audit).
        const todo = part.filter((p) => !doneIds.current.has(p.id));
        const fresh = todo.filter((p) => !p.print_count);
        const again = todo.filter((p) => p.print_count);
        if (fresh.length) {
          await packetService.recordPrint(fresh.map((p) => String(p.id)), { reprint: false });
          fresh.forEach((p) => doneIds.current.add(p.id));
        }
        if (again.length) {
          await packetService.recordPrint(again.map((p) => String(p.id)), { reprint, reason: reason.trim() || undefined });
          again.forEach((p) => doneIds.current.add(p.id));
        }
        at += part.length;
        setRecorded(at);
      }
      toast.success(`${at - recorded} label${at - recorded === 1 ? "" : "s"} recorded`);
      onDone?.();
      if (at >= packets.length) {
        onClose();
      } else {
        // Some were never sent: back to print the rest.
        setStep("SETUP");
        toast(`${packets.length - at} labels still to print — press Print for the rest`, { icon: "🖨️", duration: 8000 });
      }
    } catch (e) {
      toast.error(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Shell title={reprint ? "Reprint QR label" : `Print ${packets.length} QR label${packets.length === 1 ? "" : "s"}`} onClose={onClose} size="wide"
      footer={step === "ASK" ? <>
        <button type="button" className="btn-secondary" onClick={() => { setSent(recorded); setStep("SETUP"); }}>Not printed — try again</button>
        <button type="button" className="btn-primary" onClick={record} disabled={busy}>
          <CheckCircle2 size={15} aria-hidden="true" /> {busy ? "Saving…" : direct && sent - recorded < left ? `Yes, ${sent - recorded} labels printed` : "Yes, the labels printed"}
        </button>
      </> : <>
        <button type="button" className="btn-secondary" onClick={onClose} disabled={printing} title={printing ? "Wait until printing ends, then record what printed" : undefined}>Close</button>
        <button type="button" className="btn-primary" onClick={print} disabled={(reprint && !reason.trim()) || !sizeOk || printing || (direct && !printer)}>
          <Printer size={15} aria-hidden="true" /> {printing ? `Printing ${sent} of ${packets.length} label${packets.length === 1 ? "" : "s"}… keep this open` : recorded > 0 ? `Print the other ${left}` : direct ? "Print" : "Print (print window)"}
        </button>
      </>}>
      {step === "ASK" ? (
        <p className="text-[14px] text-slate-700 dark:text-slate-200">Did the {packets.length} label{packets.length === 1 ? "" : "s"} come out of the printer? Only then is the print recorded.</p>
      ) : (
        // Settings on the left, the label on the right — the whole dialog on one
        // screen, no scrolling to see the preview (17 Nov 2026: "ise scroll na karna pade").
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_300px]">
        <div className="min-w-0 space-y-3">
          <LabelSizePicker ls={ls} />
          {reprint && (
            <Field label="Why print again" required hint="Torn, lost, faded … — kept with the print history">
              <input className={inputCls(false, "w-full")} maxLength={255} value={reason} onChange={(e) => setReason(e.target.value)} autoFocus />
            </Field>
          )}
          {direct ? (
            <>
              <div className="flex flex-wrap items-center gap-2 rounded-lg bg-emerald-50 px-3 py-2 text-[12.5px] text-emerald-800 dark:bg-emerald-500/10 dark:text-emerald-200">
                <span className="font-semibold">Direct print</span> — straight to
                <select className={inputCls(false, "w-56 py-1 text-[12.5px]")} value={printer} onChange={(e) => setPrinter(e.target.value)}>
                  {(helper.data.printers || []).map((n) => <option key={n} value={n}>{n}</option>)}
                </select>
                no print window.
              </div>
              {sizeOk && <TuneControls tune={tune} setTune={setTune} size={size} packet={packets[0]} />}
            </>
          ) : (
            <>
              {!helper.isLoading && (
                <p className="rounded-lg bg-amber-50 px-3 py-2 text-[12.5px] text-amber-800 dark:bg-amber-500/10 dark:text-amber-200">
                  Direct print is off on this PC: the DX label helper is not running (tools/label-helper → install-autostart.bat).
                  The browser's print window will open instead.{" "}
                  <button type="button" className="font-semibold underline" onClick={() => helper.refetch()}>Check again</button>
                </p>
              )}
            </>
          )}
          <p className="text-[12px] text-slate-500 dark:text-slate-400">The QR carries each packet's own code. No price is printed. Printing never adds stock.</p>
        </div>
        <div className="lg:sticky lg:top-0 lg:self-start">
          <p className="mb-1.5 text-[12px] font-semibold text-slate-600 dark:text-slate-300">Preview</p>
          {direct ? (picture && (
            <div className="flex justify-center rounded-lg border border-slate-200 bg-slate-100 p-3 dark:border-navy-700">
              <img src={picture} alt="Label as it will print" className="w-full max-w-[270px] border border-slate-300 bg-white shadow-sm"
                style={{ imageRendering: "pixelated" }} />
            </div>
          )) : <LabelPreview html={preview} size={size} sizeOk={sizeOk} />}
        </div>
        </div>
      )}
    </Shell>
  );
}

// ---- cancel ----------------------------------------------------------------------------------

// Undo a receipt's verification made by mistake (4 Nov 2026: "haan bna de"):
// it waits for its count again; the old count and the reason go in the Audit
// Trail. Offered only while no label of it is live.
export function UnverifyDialog({ receipt, onClose, onDone }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const undo = async () => {
    if (!reason.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const r = await packetService.unverify(receipt.id, reason.trim());
      toast.success(r.data.message);
      onDone?.();
      onClose();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Shell title={`Undo verify — ${receipt.part?.part_no || ""}${receipt.gate_entry_no ? ` · Gate entry ${receipt.gate_entry_no}` : ""}`} onClose={onClose}
      footer={<>
        <button type="button" className="btn-secondary" onClick={onClose}>Keep it</button>
        <button type="button" className="btn-danger" onClick={undo} disabled={!reason.trim() || busy}>{busy ? "Undoing…" : "Undo verify"}</button>
      </>}>
      <p className="text-[13px] text-slate-600 dark:text-slate-300">
        {receipt.part?.part_no} · counted {num(receipt.verified_qty)} {receipt.uom || ""}
        {receipt.verified_by ? ` by ${receipt.verified_by}` : ""} — the receipt goes back to "To verify" and waits for its
        count again. Stock does not change. The old count and your reason are kept in the Audit Trail.
      </p>
      <Field label="Why" required hint="Wrong receipt, testing …">
        <input className={inputCls(false, "w-full")} maxLength={150} value={reason} onChange={(e) => setReason(e.target.value)} autoFocus />
      </Field>
      {error && <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-[12.5px] text-rose-700">{error}</p>}
    </Shell>
  );
}

export function CancelDialog({ packet, onClose, onDone }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const cancel = async () => {
    if (!reason.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const r = await packetService.cancel(String(packet.id), reason.trim());
      toast.success(r.data.message);
      onDone?.();
      onClose();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Shell title={`Cancel packet ${packet.code}`} onClose={onClose}
      footer={<>
        <button type="button" className="btn-secondary" onClick={onClose}>Keep it</button>
        <button type="button" className="btn-danger" onClick={cancel} disabled={!reason.trim() || busy}>{busy ? "Cancelling…" : "Cancel packet"}</button>
      </>}>
      <p className="text-[13px] text-slate-600 dark:text-slate-300">
        {packet.part?.part_no} · {num(packet.qty)} {packet.uom || ""} — its quantity is without a label again and its label no longer
        scans as available. Remove the label from the packet. The code is never used again.
      </p>
      <Field label="Why" required hint="Packed by mistake, wrong quantity …">
        <input className={inputCls(false, "w-full")} maxLength={255} value={reason} onChange={(e) => setReason(e.target.value)} autoFocus />
      </Field>
      {error && <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-[12.5px] text-rose-700">{error}</p>}
    </Shell>
  );
}
