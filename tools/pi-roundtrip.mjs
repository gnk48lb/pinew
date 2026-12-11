// tools/pi-roundtrip.mjs <pi dist dir>
//
// Runs pi's OWN edit and write tools (from the given pi install) on awkward files and says what happened to the bytes.
// No model, no gateway, nothing leaves the temp dir. It exists because experimental/edit-fidelity.ts guards against damage
// these tools may do, and whether the damage is real depends on the pi version (FACTS N44):
//
//   node tools/pi-roundtrip.mjs ~/.pi/agent/releases/1.8.0/node_modules/@earendil-works/pi-coding-agent/dist
//   node tools/pi-roundtrip.mjs /root/rt/node_modules/@earendil-works/pi-coding-agent/dist        (the sandbox's pinned pi)
//
// "preserved" = the file after the edit equals the file before it with only the edited text replaced.
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { pathToFileURL } from "node:url";

const dist = process.argv[2];
if (!dist) {
	console.error("usage: node tools/pi-roundtrip.mjs <pi dist dir, the one that holds core/tools/edit.js>");
	process.exit(2);
}
const load = (f) => import(pathToFileURL(join(dist, "core", "tools", f)).href);
const { createEditTool } = await load("edit.js");
const { createWriteTool } = await load("write.js");
let version = "?";
try {
	version = JSON.parse(readFileSync(join(dirname(dist), "package.json"), "utf8")).version;
} catch {}

const dir = mkdtempSync(join(tmpdir(), "pi-roundtrip-"));
const edit = createEditTool(dir);
const write = createWriteTool(dir);
const hex = (b) => Buffer.from(b).toString("hex").replace(/(..)/g, "$1 ").trim();
const rows = [];

async function runEdit(label, before, oldText, newText, expected) {
	const name = "f" + rows.length + ".txt";
	writeFileSync(join(dir, name), before);
	let err = "";
	try {
		await edit.execute("rt-" + rows.length, { path: name, edits: [{ oldText, newText }] });
	} catch (e) {
		err = " (the tool refused: " + String(e && e.message ? e.message : e).slice(0, 60) + ")";
	}
	const after = readFileSync(join(dir, name));
	const same = Buffer.compare(after, Buffer.from(expected)) === 0;
	rows.push({ tool: "edit", label, verdict: (same ? "preserved" : "DAMAGED") + err, before: hex(before), after: hex(after) });
}

const b = (s) => Buffer.from(s, "latin1");
await runEdit("mixed CRLF + LF", b("a\r\nb\nc\r\n"), "b", "B", b("a\r\nB\nc\r\n"));
await runEdit("all CRLF", b("a\r\nb\r\nc\r\n"), "b", "B", b("a\r\nB\r\nc\r\n"));
await runEdit("lone CR", b("a\rb\rc\r"), "b", "B", b("a\rB\rc\r"));
await runEdit("Latin-1, not UTF-8", Buffer.from([0x63, 0x61, 0x66, 0xe9, 0x0a, 0x78, 0x0a]), "x", "y", Buffer.from([0x63, 0x61, 0x66, 0xe9, 0x0a, 0x79, 0x0a]));
await runEdit("UTF-8 with BOM", Buffer.from("﻿a\nb\n", "utf8"), "b", "B", Buffer.from("﻿a\nB\n", "utf8"));

writeFileSync(join(dir, "w.txt"), b("a\r\nb\r\n"));
await write.execute("rt-w", { path: "w.txt", content: "a\nB\n" });
const w = readFileSync(join(dir, "w.txt"));
rows.push({ tool: "write", label: "over an all-CRLF file", verdict: Buffer.compare(w, b("a\r\nB\r\n")) === 0 ? "preserved" : "DAMAGED (writes the model's LF text as given)", before: hex(b("a\r\nb\r\n")), after: hex(w) });

console.log("pi " + version + " (" + dist + ")");
for (const r of rows) console.log(r.tool.padEnd(6) + r.label.padEnd(24) + r.verdict.padEnd(14) + "  before " + r.before.padEnd(26) + " after " + r.after);
rmSync(dir, { recursive: true, force: true });
