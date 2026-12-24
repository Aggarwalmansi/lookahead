// Runs Lookahead's own safety code (lookahead.zip, checker.py) in Pyodide.
// The visitor's text stays in this worker: the only requests are the downloads below.
const CDN = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/";

async function get(name) {
  const r = await fetch(new URL(name, self.location.href));
  if (!r.ok) throw new Error(`${name}: HTTP ${r.status}`);
  return r;
}

async function start() {
  const { loadPyodide } = await import(`${CDN}pyodide.mjs`);
  const py = await loadPyodide({ indexURL: CDN });
  await py.loadPackage(["pydantic", "pyyaml"], { messageCallback: () => {} });
  py.unpackArchive(await (await get("lookahead.zip")).arrayBuffer(), "zip");
  py.runPython(await (await get("checker.py")).text());
  return {
    command: py.globals.get("check_command"),
    address: py.globals.get("check_address"),
  };
}

let ready;
self.onmessage = async ({ data }) => {
  try {
    ready ??= start();
    const check = (await ready)[data.kind];
    self.postMessage({ id: data.id, answer: JSON.parse(check(...data.values)) });
  } catch (e) {
    ready = undefined; // let the visitor try again
    self.postMessage({ id: data.id, error: String(e.message ?? e) });
  }
};
