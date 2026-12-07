import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const root = fileURLToPath(new URL("../../", import.meta.url));
const data = await mkdtemp(join(tmpdir(), "magical-engine-grant-"));
const python = process.env.MAGICAL_QA_PYTHON ??
  join(root, process.platform === "win32" ? ".venv/Scripts/python.exe" : ".venv/bin/python");
const env = Object.fromEntries(Object.entries(process.env).filter(([name]) =>
  !name.startsWith("MAGICAL_ENGINE_") && name !== "OPENROUTER_API_KEY"));
const server = spawn(python, ["-u", "-c", `
import os, socket, sys
from pathlib import Path
import httpx, uvicorn
from magical_engine.api import create_app

def reject_outbound(request):
    raise AssertionError("Grant regression must not dispatch inference")

os.environ["MAGICAL_ENGINE_DECISION_API_KEY"] = "qa-grant-synthetic"
app = create_app(Path(sys.argv[1]), httpx.MockTransport(reject_outbound))
listener = socket.socket()
listener.bind(("127.0.0.1", 0))
print(listener.getsockname()[1])
uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error")).run(sockets=[listener])
`, data], { cwd: root, env, stdio: ["ignore", "pipe", "inherit"], windowsHide: true });
const stopped = new Promise(resolve => server.once("close", resolve));
const lines = createInterface({ input: server.stdout });
const debug = "?view=authoritative";
const profilePath = "/api/decision-native-inference" + debug;
const grantPath = "/api/decision-native-grant";
const limits = { max_dispatches: 3, total_questions: 9, total_body_bytes: 98304 };
const initialProfile = {
  enabled: true, model: "typesafe/jev-1.13", provider_slug: "typesafe",
  returned_models: ["typesafe/jev-1.13-20260917"], returned_provider: "TypeSafe",
  route_approved: true, data_collection: "deny", timeout_ms: 1000,
  budget_policy: { ...limits, max_body_bytes: 32768 }, expected_revision: null,
};

let browser;
try {
  const port = await new Promise((resolve, reject) => {
    lines.once("line", resolve);
    server.once("error", reject);
    server.once("exit", code => reject(new Error("QA server exited with code " + code)));
  });
  assert.match(port, /^\d+$/);
  const base = "http://127.0.0.1:" + port;
  async function api(path, method = "GET", body) {
    const response = await fetch(base + path, {
      method, headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(5000),
    });
    assert(response.ok, path + ": " + response.status);
    return response.json();
  }
  for (let attempt = 0; ; attempt++) {
    try {
      await api("/openapi.json");
      break;
    } catch (error) {
      if (attempt === 30) throw error;
      await new Promise(resolve => setTimeout(resolve, 100));
    }
  }
  const group = await api("/api/sessions", "POST", {
    mode: "group", world_id: "trien-lam-thang-muoi", npc_ids: ["khanh", "ha", "phuc"],
  });
  const scope = "/api/sessions/" + group.id;
  await api(scope + "/generation-mode", "PUT", { mode: "sequential", context_mode: "isolated" });
  await api(scope + "/rounds", "POST", { text: "Synthetic grant regression fixture." });
  const profile = (await api(profilePath, "PUT", initialProfile)).profile;
  browser = await chromium.launch({
    channel: process.env.MAGICAL_QA_BROWSER ?? "chrome", args: ["--disable-background-networking"],
  });
  const page = await browser.newPage();
  const writes = [];
  const dialogs = [];
  page.on("dialog", async dialog => {
    dialogs.push(dialog.type());
    await dialog.dismiss();
  });
  page.on("request", request => {
    if (request.url().includes(grantPath)) writes.push(request.method());
  });
  const status = page.locator("#decision-config-status");
  const issue = page.locator("#issue-native-grant");
  const revoke = page.locator("#revoke-native-grant");
  const review = page.locator("#native-grant-confirmation");
  const confirm = page.locator("#confirm-native-grant");
  const cancel = page.locator("#cancel-native-grant");
  const config = page.locator("#decision-config-dialog");
  const form = page.locator("#decision-native-grant-form");
  const dispatches = form.locator("[name=max_dispatches]");

  async function openConfiguration() {
    await page.locator(".session-button").first().click();
    await page.locator("#authoritative-history").check();
    await page.getByText("Decision Inspector (debug)", { exact: true }).click();
    await page.locator("#open-decision-config").click();
    await status.getByText(/Credential Decision/).waitFor();
  }
  async function fillGrant(count = 1) {
    await dispatches.fill(String(count));
    await form.locator("[name=total_questions]").fill("3");
    await form.locator("[name=total_body_bytes]").fill("32768");
  }
  async function confirmStatus(code, method = "POST") {
    const reply = page.waitForResponse(response =>
      response.url().includes(grantPath) && response.request().method() === method);
    await confirm.click();
    assert.equal((await reply).status(), code);
  }
  function closeConfiguration() {
    return config.locator("[data-close=decision-config-dialog]").click();
  }

  await page.goto(base);
  await openConfiguration();
  await fillGrant(0);
  await issue.click();
  assert.equal(await dispatches.evaluate(input => input.validity.rangeUnderflow), true);
  assert(await review.isHidden());
  assert.deepEqual(writes, []);

  await fillGrant();
  await issue.click();
  const summary = await review.innerText();
  for (const value of ["Cấp grant native", "typesafe", profile.model, profile.revision, "1 request", "3 câu", "32768 byte"]) {
    assert(summary.includes(value), value);
  }
  await cancel.click();
  await status.getByText(/Đã hủy/).waitFor();
  assert.deepEqual(writes, []);
  assert.equal((await api(profilePath)).grant, null);

  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route("**/api/decision-native-grant?*", async route => {
    await pending;
    await route.continue();
  }, { times: 1 });
  try {
    const started = page.waitForRequest(request => request.url().includes(grantPath));
    await issue.click();
    await confirm.evaluate(button => { button.click(); button.click(); });
    await started;
    assert(await review.isHidden());
    assert(await form.evaluate(element => element.inert));
    assert.deepEqual(writes, ["POST"]);
  } finally {
    release();
  }
  await status.getByText(/Grant active.*1 request/).waitFor();
  const issued = (await api(profilePath)).grant;
  assert((await status.innerText()).includes(issued.id));
  assert(await revoke.isEnabled());

  await page.reload();
  await openConfiguration();
  await status.getByText(issued.id, { exact: false }).waitFor();
  await closeConfiguration();
  await page.locator("#decision-mode").selectOption("native");
  await page.locator("#decision-native-catalog input").first().check();
  await page.locator("#decision-preview").click();
  await page.locator("#decision-evaluate").waitFor();
  await page.waitForFunction(() => !document.querySelector("#decision-evaluate").disabled);
  await page.locator("#open-decision-config").click();
  await status.getByText(issued.id, { exact: false }).waitFor();
  await fillGrant(2);
  await issue.click();
  await review.getByText(/Thay thế grant native/).waitFor();
  await confirmStatus(201);
  await status.getByText(/Grant active.*2 request/).waitFor();
  const replaced = (await api(profilePath)).grant;
  assert.notEqual(replaced.id, issued.id);
  await closeConfiguration();
  assert(await page.locator("#decision-evaluate").isDisabled());

  await page.locator("#open-decision-config").click();
  await status.getByText(replaced.id, { exact: false }).waitFor();
  await fillGrant(4);
  await issue.click();
  await confirmStatus(422);
  await status.getByText(/Grant vượt policy/).waitFor();
  assert.equal(await status.getAttribute("data-error"), "true");
  assert.equal((await api(profilePath)).grant.id, replaced.id);

  await revoke.click();
  await review.getByText(/Thu hồi grant native/).waitFor();
  await confirmStatus(204, "DELETE");
  await status.getByText(/grant_unavailable/).waitFor();
  assert(await revoke.isDisabled());
  assert.equal((await api(profilePath)).grant, null);

  await fillGrant();
  await issue.click();
  await api(profilePath, "PUT", { ...initialProfile, expected_revision: profile.revision });
  await confirmStatus(409);
  await status.getByText(/Grant không khớp Native Decision profile/).waitFor();
  assert.equal(await status.getAttribute("data-error"), "true");
  assert.deepEqual(writes, ["POST", "POST", "POST", "DELETE", "POST"]);
  assert.deepEqual(dialogs, []);
  assert.equal((await api(profilePath)).grant, null);
  console.log("Native grant browser PASS: issue, cancel, replace, revoke, backend rejection, revision conflict, invalid budget, pending/double-click, reload");
} finally {
  await browser?.close();
  server.kill();
  await stopped;
  await rm(data, { recursive: true, force: true });
}
