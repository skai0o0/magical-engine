import "./style.css";

interface Npc { id: string; name: string; summary: string }
interface World { id: string; name: string; summary: string; npcs: Npc[] }
interface SessionEntry { id: string; world_id: string; npc_id: string; created_at: string }
interface SessionContext {
  system_prompt: string; character_card: string; user_persona: string; world_context: string; scenario: string;
}
interface ContextSnapshot {
  sources: Omit<SessionContext, "scenario"> & { scenario?: string };
  history: { role: string; content: string }[];
  user_input: string;
}
interface Budget {
  estimated_input: number;
  reserved: number;
  window: number;
  bytes_per_token?: number;
  output_reserved?: number;
  reasoning_reserved?: number;
}
interface Turn extends ContextSnapshot {
  id: string;
  response: string;
  model: string | null;
  latency_ms: number;
  usage: Record<string, number> | null;
  raw_response: { finish_reason?: string };
  request: object;
  budget: Budget;
}
interface Session extends SessionEntry { context: SessionContext; turns: Turn[] }
interface Baseline { id: string; npc_id: string; comment: string; approved_at: string }
interface Config {
  settings: Record<string, string | number | boolean | null> | null;
  key_available: Record<string, boolean>;
}
type TurnEvent =
  | ({ type: "request"; payload: object; budget: Budget } & ContextSnapshot)
  | { type: "delta"; text: string }
  | { type: "done"; turn: Turn }
  | { type: "error"; message: string };

function get<T extends HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

function element<K extends keyof HTMLElementTagNameMap>(
  tag: K, text = "", className = "",
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function showStatus(target: HTMLElement, message: string, error = false) {
  target.textContent = message;
  target.dataset.error = String(error);
}

function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "Ứng dụng gặp lỗi.";
}

async function request(path: string, method = "GET", body?: object) {
  const response = await fetch(path, {
    method,
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  });
  if (!response.ok) {
    const result = await response.json().catch(() => null) as { detail?: string } | null;
    throw new Error(result?.detail ?? `API trả lỗi HTTP ${response.status}.`);
  }
  return response;
}

async function api<T>(path: string, method = "GET", body?: object): Promise<T> {
  return (await request(path, method, body)).json() as Promise<T>;
}

const worldSelect = get<HTMLSelectElement>("world");
const npcSelect = get<HTMLSelectElement>("npc");
const sessionForm = get<HTMLFormElement>("new-session");
const history = get("history");
const status = get("status");
const send = get<HTMLButtonElement>("send");
const regenerate = get<HTMLButtonElement>("regenerate");
const message = get<HTMLTextAreaElement>("message");
const pendingTurn = get("pending-turn");
const contextForm = get<HTMLFormElement>("context-form");
const systemPrompt = get<HTMLTextAreaElement>("system-prompt");
const characterCard = get<HTMLTextAreaElement>("character-card");
const userPersona = get<HTMLTextAreaElement>("user-persona");
const worldContext = get<HTMLTextAreaElement>("world-context");
const scenario = get<HTMLTextAreaElement>("scenario");
const requestBody = get("request-body");
const requestMeta = get("request-meta");
const requestLayers = get("request-layers");
const requestJson = get<HTMLDetailsElement>("request-json");
const configDialog = get<HTMLDialogElement>("config-dialog");
const configForm = get<HTMLFormElement>("config-form");
const configStatus = get("config-status");
const baselineDialog = get<HTMLDialogElement>("baseline-dialog");
const baselineComment = get<HTMLTextAreaElement>("baseline-comment");
const baselineStatus = get("baseline-status");
const dateFormatter = new Intl.DateTimeFormat("vi-VN", { dateStyle: "short", timeStyle: "short" });

let worlds: World[] = [];
let sessions: SessionEntry[] = [];
let config: Config = { settings: null, key_available: {} };
let session: Session | null = null;
let busy = false;
let approvalTurn: Turn | null = null;

function worldFor(id: string) { return worlds.find(world => world.id === id); }
function npcFor(world: string, npc: string) { return worldFor(world)?.npcs.find(item => item.id === npc); }
function sessionPath() { return `/api/sessions/${session?.id}`; }

function syncControls() {
  contextForm.querySelectorAll("button, textarea").forEach(control => {
    (control as HTMLButtonElement | HTMLTextAreaElement).disabled = busy;
  });
  for (const control of sessionForm.querySelectorAll("button, select")) {
    (control as HTMLButtonElement | HTMLSelectElement).disabled = busy || worlds.length === 0;
  }
  for (const control of document.querySelectorAll<HTMLButtonElement>(".session-button, .approve")) {
    control.disabled = busy;
  }
  get<HTMLButtonElement>("open-config").disabled = busy;
  send.disabled = busy || !session || !config.settings;
  regenerate.disabled = send.disabled || !session?.turns.length;
  message.disabled = busy || !session;
}

function renderNpcs() {
  const world = worldFor(worldSelect.value);
  get("world-summary").textContent = world?.summary ?? "";
  npcSelect.replaceChildren(...(world?.npcs ?? []).map(npc => new Option(npc.name, npc.id)));
  renderNpcSummary();
}

function renderNpcSummary() {
  get("npc-summary").textContent = npcFor(worldSelect.value, npcSelect.value)?.summary ?? "";
}

function renderSessions() {
  const list = get("sessions");
  list.replaceChildren();
  if (!sessions.length) list.append(element("p", "Chưa có phiên.", "muted"));
  for (const item of sessions) {
    const name = npcFor(item.world_id, item.npc_id)?.name ?? item.npc_id;
    const button = element("button", name, "session-button");
    button.type = "button";
    button.setAttribute("aria-current", String(item.id === session?.id));
    button.append(element("small", dateFormatter.format(new Date(item.created_at)), "muted"));
    button.onclick = () => void openSession(item.id);
    list.append(button);
  }
}

function inspect(payload: object, budget: Budget, snapshot: ContextSnapshot, turn?: Turn) {
  const { sources, history, user_input } = snapshot;
  const encoder = new TextEncoder();
  const layers: { name: string; messages: { role: string; content: string }[] }[] = [
    { name: "System Prompt", messages: [{ role: "", content: sources.system_prompt }] },
    { name: "Character Card", messages: [{ role: "", content: sources.character_card }] },
    { name: "User Persona", messages: [{ role: "", content: sources.user_persona }] },
    { name: sources.scenario === undefined ? "World Context (gộp Scenario ở lượt cũ)" : "World Context",
      messages: [{ role: "", content: sources.world_context }] },
    { name: "Scenario", messages: sources.scenario === undefined
      ? [] : [{ role: "", content: sources.scenario }] },
    { name: "Conversation History", messages: history },
    { name: "Current User Input", messages: [{ role: "", content: user_input }] },
  ];
  requestLayers.replaceChildren();
  for (const layer of layers) {
    const bytes = layer.messages.reduce((sum, item) => sum + encoder.encode(item.content).length, 0);
    const section = element("details", "", "context-layer");
    section.append(element("summary", `${layer.name} · ${bytes.toLocaleString("vi-VN")} byte`));
    if (!layer.messages.length) {
      section.append(element("p", layer.name === "Scenario" ? "Lượt cũ chưa tách Scenario." : "Chưa có lịch sử.", "muted"));
    }
    for (const item of layer.messages) {
      if (item.role) section.append(element("p", item.role, "muted"));
      if (item.content) {
        const content = element("pre", item.content);
        content.tabIndex = 0;
        section.append(content);
      } else {
        section.append(element("p", "Trống.", "muted"));
      }
    }
    requestLayers.append(section);
  }
  const number = new Intl.NumberFormat("vi-VN");
  const factor = new Intl.NumberFormat("vi-VN", { maximumSignificantDigits: 17 });
  const details = [
    `Input ước lượng trước inference: ${number.format(budget.estimated_input)} token`,
    `Hệ số: ${factor.format(budget.bytes_per_token ?? 1)} byte/token`,
    `Context window: ${number.format(budget.window)} token`,
  ];
  if (budget.output_reserved === undefined) {
    details.push(`Dự phòng output và reasoning: ${number.format(budget.reserved)} token`);
  } else {
    details.push(`Dự phòng output: ${number.format(budget.output_reserved)} token`);
    if (budget.reasoning_reserved) {
      details.push(`Dự phòng reasoning riêng: ${number.format(budget.reasoning_reserved)} token`);
    }
  }
  if (turn) {
    const usage = turn.usage;
    details.push("Token provider báo:");
    details.push(
      `Prompt: ${usage?.prompt_tokens === undefined ? "chưa cung cấp" : number.format(usage.prompt_tokens)}`,
      `Completion: ${usage?.completion_tokens === undefined ? "chưa cung cấp" : number.format(usage.completion_tokens)}`,
    );
    if (usage?.reasoning_tokens !== undefined) details.push(`Reasoning: ${number.format(usage.reasoning_tokens)}`);
    if (usage?.total_tokens !== undefined) details.push(`Tổng: ${number.format(usage.total_tokens)}`);
    details.push(`Độ trễ ${turn.latency_ms} ms`, `Model thực tế: ${turn.model ?? "Provider chưa cung cấp"}`);
    if (turn.raw_response.finish_reason === "length") details.push("Provider đã chạm giới hạn output.");
  }
  requestMeta.textContent = details.join(" · ");
  requestBody.textContent = JSON.stringify(payload, null, 2);
  requestJson.hidden = false;
}

function textMessage(author: string, text: string, className = "") {
  const article = element("article", "", `message ${className}`);
  article.append(element("strong", author), element("p", text));
  return article;
}

function renderHistory() {
  history.replaceChildren();
  const npcName = session && (npcFor(session.world_id, session.npc_id)?.name ?? session.npc_id);
  get("thread-title").textContent = npcName || "Playtest nhập vai";
  get("thread-subtitle").textContent = session
    ? worldFor(session.world_id)?.name ?? "" : "Chọn một nhân vật để bắt đầu.";
  if (!session) {
    history.append(element("p", "Hội thoại của phiên sẽ hiện ở đây.", "muted"));
    return;
  }
  if (!session.turns.length) {
    if (session.context.scenario) history.append(element("p", session.context.scenario, "opening muted"));
  }
  for (const turn of session.turns) {
    history.append(textMessage("Bạn", turn.user_input, "user"));
    const response = textMessage(npcName || "NPC", turn.response);
    const actions = element("div", "", "message-actions");
    const view = element("button", "Xem context", "text-button");
    view.type = "button";
    view.onclick = () => {
      inspect(turn.request, turn.budget, turn, turn);
      const panel = get<HTMLDetailsElement>("request-panel");
      panel.open = true;
      panel.querySelector("summary")?.focus();
    };
    const approve = element("button", "Đánh dấu baseline", "text-button approve");
    approve.type = "button";
    approve.onclick = () => {
      approvalTurn = turn;
      baselineComment.value = "";
      showStatus(baselineStatus, "");
      baselineDialog.showModal();
    };
    actions.append(view, approve);
    response.append(actions);
    history.append(response);
  }
}

function displaySession(next: Session) {
  session = next;
  localStorage.setItem("magical-engine.session", next.id);
  contextForm.hidden = false;
  get("context-empty").hidden = true;
  systemPrompt.value = next.context.system_prompt;
  characterCard.value = next.context.character_card;
  userPersona.value = next.context.user_persona;
  worldContext.value = next.context.world_context;
  scenario.value = next.context.scenario;
  requestJson.hidden = true;
  requestLayers.replaceChildren();
  requestBody.textContent = "";
  requestMeta.textContent = "Chưa có lượt inference.";
  const last = next.turns.at(-1);
  if (last) inspect(last.request, last.budget, last, last);
  message.value = "";
  renderHistory();
  renderSessions();
  syncControls();
  showStatus(status, config.settings ? "" : "Hãy lưu cấu hình inference trước khi gửi.");
}

async function withBusy(action: () => Promise<void>) {
  if (busy) return;
  busy = true;
  syncControls();
  try {
    await action();
  } catch (error) {
    showStatus(status, errorMessage(error), true);
  } finally {
    busy = false;
    syncControls();
  }
}

async function openSession(id: string) {
  await withBusy(async () => displaySession(await api<Session>(`/api/sessions/${id}`)));
}

function contextFields(previous: SessionContext): SessionContext {
  // Textareas normalize line endings. Keep the original value for unedited sources.
  const edited = (field: HTMLTextAreaElement, original: string) =>
    field.value === original.replace(/\r\n?/g, "\n") ? original : field.value;
  return {
    system_prompt: edited(systemPrompt, previous.system_prompt),
    character_card: edited(characterCard, previous.character_card),
    user_persona: edited(userPersona, previous.user_persona),
    world_context: edited(worldContext, previous.world_context),
    scenario: edited(scenario, previous.scenario),
  };
}

async function saveContextIfChanged() {
  if (!session) return;
  const previous = session.context;
  const edits = contextFields(previous);
  if ((Object.keys(edits) as (keyof SessionContext)[]).some(key => edits[key] !== previous[key])) {
    session = await api<Session>(sessionPath() + "/context", "PUT", edits);
  }
}

async function streamTurn(body: object, onEvent: (event: TurnEvent) => void) {
  const response = await request(sessionPath() + "/turns", "POST", body);
  if (!response.body) throw new Error("Trình duyệt không đọc được phản hồi.");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const item = await reader.read();
      if (item.done) break;
      buffer += item.value;
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        if (line.trim()) onEvent(JSON.parse(line) as TurnEvent);
      }
    }
    if (buffer.trim()) onEvent(JSON.parse(buffer) as TurnEvent);
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

async function runTurn(isRegenerate: boolean) {
  await withBusy(async () => {
    if (!session) return;
    const last = session.turns.at(-1);
    const text = message.value;
    if (isRegenerate && !last) return;
    if (!isRegenerate) await saveContextIfChanged();
    let completed: Turn | null = null;
    let output = "";
    const preview = element("p", "", "opening");
    pendingTurn.replaceChildren(preview);
    showStatus(status, isRegenerate ? "Đang tạo lại phản hồi…" : "Đang chờ phản hồi…");
    try {
      await streamTurn(isRegenerate ? { regenerate_id: last?.id } : { text }, event => {
        if (event.type === "request") inspect(event.payload, event.budget, event);
        if (event.type === "delta") {
          output += event.text;
          preview.textContent = output;
          pendingTurn.hidden = false;
        }
        if (event.type === "error") throw new Error(event.message);
        if (event.type === "done") completed = event.turn;
      });
      const turn = completed as Turn | null;
      if (!turn) throw new Error("Luồng phản hồi đã ngắt. Mở lại phiên để kiểm tra lượt đã lưu.");
      if (isRegenerate) session.turns.pop();
      session.turns.push(turn);
      if (!isRegenerate) message.value = "";
      renderHistory();
      inspect(turn.request, turn.budget, turn, turn);
      showStatus(status, "Đã lưu lượt.");
      history.lastElementChild?.scrollIntoView({ block: "nearest" });
    } finally {
      pendingTurn.hidden = true;
      pendingTurn.replaceChildren();
    }
  });
}

function configField(name: string) {
  return configForm.elements.namedItem(name) as HTMLInputElement | HTMLSelectElement;
}

function checked(name: string) { return (configField(name) as HTMLInputElement).checked; }

function syncProfileFields() {
  const openRouter = configField("provider").value === "openrouter";
  const keyName = openRouter ? "OPENROUTER_API_KEY" : "MAGICAL_ENGINE_API_KEY";
  const loaded = config.key_available[configField("provider").value];
  get("key-status").textContent = loaded
    ? `${keyName} đã có trên server.`
    : openRouter
      ? `Cần đặt ${keyName} trên server.`
      : `Chỉ cần đặt ${keyName} nếu server yêu cầu API key.`;
  get("output-field-label").hidden = openRouter;
  get("reasoning-field-label").hidden = openRouter;
  get("reasoning-reserve-label").hidden = checked("output_includes_reasoning");
  configField("reasoning_effort").disabled = !openRouter && !checked("reasoning_field");
  configField("include_stream_usage").disabled = !checked("streaming");
}

async function renderBaselines() {
  const entries = await api<Baseline[]>("/api/baselines");
  const list = get("baselines");
  list.replaceChildren();
  if (!entries.length) list.append(element("p", "Chưa có baseline đã phê duyệt.", "muted"));
  for (const entry of entries) {
    const row = element("div", "", "baseline-entry");
    const name = worlds.flatMap(world => world.npcs).find(npc => npc.id === entry.npc_id)?.name;
    row.append(element("p", `${name ?? entry.npc_id} · ${dateFormatter.format(new Date(entry.approved_at))}`, "muted"));
    row.append(element("p", entry.comment, "baseline-comment"));
    const link = element("a", "Xuất JSON", "export");
    link.href = `/api/baselines/${entry.id}`;
    row.append(link);
    list.append(row);
  }
}

worldSelect.onchange = renderNpcs;
npcSelect.onchange = renderNpcSummary;
sessionForm.onsubmit = event => {
  event.preventDefault();
  void withBusy(async () => {
    const created = await api<Session>("/api/sessions", "POST", {
      world_id: worldSelect.value, npc_id: npcSelect.value,
    });
    sessions.unshift(created);
    displaySession(created);
  });
};
contextForm.onsubmit = event => {
  event.preventDefault();
  void withBusy(async () => {
    await saveContextIfChanged();
    renderHistory();
    showStatus(status, "Đã lưu dữ liệu cho lượt mới trong phiên.");
  });
};
get<HTMLButtonElement>("reset-system-prompt").onclick = () => {
  void withBusy(async () => {
    const defaults = await api<{ system_prompt: string }>("/api/context-defaults");
    systemPrompt.value = defaults.system_prompt;
    showStatus(status, "Đã điền prompt mặc định. Chọn Lưu và áp dụng cho phiên để lưu.");
  });
};
get<HTMLFormElement>("send-message").onsubmit = event => {
  event.preventDefault();
  void runTurn(false);
};
regenerate.onclick = () => void runTurn(true);

get("open-config").onclick = () => {
  configForm.reset();
  for (const [name, value] of Object.entries(config.settings ?? {})) {
    const field = configField(name);
    if (field instanceof HTMLInputElement && field.type === "checkbox") field.checked = !!value;
    else field.value = value == null ? "" : String(value);
  }
  syncProfileFields();
  showStatus(configStatus, "");
  configDialog.showModal();
};
configForm.onchange = syncProfileFields;
configForm.onsubmit = async event => {
  event.preventDefault();
  const submit = configForm.querySelector<HTMLButtonElement>('button[type="submit"]')!;
  if (submit.disabled) return;
  const numeric = (name: string) => configField(name).value ? Number(configField(name).value) : null;
  const bytesPerToken = numeric("bytes_per_token");
  if (bytesPerToken === null || !Number.isFinite(bytesPerToken) || bytesPerToken <= 0) {
    showStatus(configStatus, "Hệ số byte/token phải là số hữu hạn lớn hơn 0.", true);
    return;
  }
  const openRouter = configField("provider").value === "openrouter";
  submit.disabled = true;
  try {
    config = await api<Config>("/api/config", "PUT", {
      provider: configField("provider").value,
      base_url: configField("base_url").value,
      model: configField("model").value,
      context_window: numeric("context_window"),
      max_output_tokens: numeric("max_output_tokens"),
      bytes_per_token: bytesPerToken,
      temperature: numeric("temperature"),
      top_p: numeric("top_p"),
      timeout_seconds: numeric("timeout_seconds"),
      output_field: openRouter ? "max_tokens" : configField("output_field").value,
      streaming: checked("streaming"),
      include_stream_usage: checked("streaming") && checked("include_stream_usage"),
      reasoning_field: !openRouter && checked("reasoning_field") ? "reasoning_effort" : null,
      reasoning_effort: configField("reasoning_effort").disabled ? null : configField("reasoning_effort").value || null,
      output_includes_reasoning: checked("output_includes_reasoning"),
      reasoning_reserve: checked("output_includes_reasoning") ? 0 : numeric("reasoning_reserve"),
    });
    configDialog.close();
    syncControls();
    showStatus(status, "Đã lưu cấu hình inference.");
  } catch (error) {
    showStatus(configStatus, errorMessage(error), true);
  } finally {
    submit.disabled = false;
  }
};

get<HTMLFormElement>("baseline-form").onsubmit = async event => {
  event.preventDefault();
  if (!session || !approvalTurn) return;
  const submit = (event.currentTarget as HTMLFormElement).querySelector<HTMLButtonElement>('button[type="submit"]')!;
  if (submit.disabled) return;
  submit.disabled = true;
  try {
    await api(sessionPath() + "/baselines", "POST", { turn_id: approvalTurn.id, comment: baselineComment.value });
    baselineDialog.close();
    showStatus(status, "Đã lưu Golden Baseline.");
    get<HTMLDetailsElement>("baseline-panel").open = true;
    await renderBaselines();
  } catch (error) {
    showStatus(baselineDialog.open ? baselineStatus : status, errorMessage(error), true);
  } finally {
    submit.disabled = false;
  }
};

for (const button of document.querySelectorAll<HTMLButtonElement>("[data-close]")) {
  button.onclick = () => get<HTMLDialogElement>(button.dataset.close!).close();
}

async function initialize() {
  await withBusy(async () => {
    const [availableWorlds, savedSessions, loadedConfig] = await Promise.all([
      api<World[]>("/api/worlds"), api<SessionEntry[]>("/api/sessions"), api<Config>("/api/config"),
    ]);
    worlds = availableWorlds;
    sessions = savedSessions;
    config = loadedConfig;
    worldSelect.replaceChildren(...worlds.map(world => new Option(world.name, world.id)));
    renderNpcs();
    renderSessions();
    const remembered = localStorage.getItem("magical-engine.session");
    const chosen = sessions.find(item => item.id === remembered) ?? sessions[0];
    if (chosen) displaySession(await api<Session>(`/api/sessions/${chosen.id}`));
    await renderBaselines();
  });
}

void initialize();
