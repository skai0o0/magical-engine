import "./style.css";
import { initializeQA } from "./qa";

interface Npc { id: string; name: string; summary: string }
interface World { id: string; name: string; summary: string; npcs: Npc[] }
interface SessionIdentity { id: string; world_id: string; created_at: string }
interface SoloEntry extends SessionIdentity { mode?: never; npc_id: string }
interface GroupEntry extends SessionIdentity { mode: "group"; npc_count: number }
type SessionEntry = SoloEntry | GroupEntry;
interface SharedContext { system_prompt: string; user_persona: string; world_context: string; scenario: string }
interface SessionContext extends SharedContext { character_card: string }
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
interface SoloSession extends SoloEntry { context: SessionContext; turns: Turn[] }
interface Participant { character_id: string; name: string; card: string | null }
interface GroupEvent {
  id: string; sequence: number; speaker_id: string; content: string; generation_id: string | null;
  observer_ids?: string[];
}
type GenerationMode = "batch" | "sequential";
type ContextMode = "full" | "isolated";
interface SequentialGeneration {
  id: string; speaker_id: string; latency_ms: number; usage: Record<string, number> | null;
  context_mode?: ContextMode;
}
interface GroupRound {
  id: string; position: number; generation_id: string | null; events: GroupEvent[];
  generation_mode: GenerationMode; state: "open" | "closed"; api_calls: number;
  generations?: SequentialGeneration[];
}
interface GroupSession extends SessionIdentity {
  mode: "group";
  context: SharedContext;
  participants: Participant[];
  rounds: GroupRound[];
  uses_solo_prompt: boolean;
  generation_mode: GenerationMode;
  context_mode: ContextMode;
  visibility_restricted?: boolean;
}
interface GroupContextSnapshot {
  sources: SharedContext;
  protocol: string;
  roster: { speaker_id: string; name: string; card: string }[];
  history: Pick<GroupRound, "id" | "position" | "events" | "generation_id">[];
  current_round?: Pick<GroupRound, "id" | "position" | "events" | "generation_id">;
  selected_speaker_id?: string;
  user_input: string;
}
interface GenerationSummary {
  id: string;
  requested_model?: string;
  returned_model?: string | null;
  usage: Record<string, number> | null;
  latency_ms: number;
  api_calls: number;
  micro_turn_count: number;
}
interface GenerationSnapshot extends GenerationSummary {
  context: GroupContextSnapshot | IsolatedContext;
  request: object;
  budget: Budget;
  raw_visible_output: string;
  event?: GroupEvent;
}
interface IsolatedContext {
  selected_npc_id: string;
  sources: SessionContext;
  public_roster: { character_id: string; name: string }[];
  protocol: string;
  history: ObservedRound[];
  current_round: ObservedRound | null;
  current_user_input: string | null;
}
interface CharacterContextPreview {
  context: IsolatedContext;
  messages: { role: "system" | "user"; content: string }[];
  budget: { estimated_input: number; bytes_per_token: number; reserved: number | null; window: number | null };
}
interface ObservedRound { round_id: string; events: { event_id: string; speaker_id: string; content: string }[] }
type GroupRequest = { type: "request"; payload: object; context: GroupContextSnapshot | IsolatedContext; budget: Budget };
type GroupEventStream =
  | GroupRequest
  | { type: "request"; context_mode: "isolated" }
  | { type: "progress"; api_calls: number; round_api_calls?: number }
  | { type: "done"; round: GroupRound; generation: GenerationSummary | null; visibility_restricted?: boolean }
  | { type: "error"; stage: string; message: string; api_calls: number };
interface InspectorLayer { name: string; messages: { role: string; content: string }[] }
type Session = SoloSession | GroupSession;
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

async function request(path: string, method = "GET", body?: object, signal?: AbortSignal) {
  const response = await fetch(path, {
    method, signal,
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  });
  if (!response.ok) {
    const result = await response.json().catch(() => null) as { detail?: string } | null;
    throw new Error(result?.detail ?? `API trả lỗi HTTP ${response.status}.`);
  }
  return response;
}

async function api<T>(path: string, method = "GET", body?: object, signal?: AbortSignal): Promise<T> {
  return (await request(path, method, body, signal)).json() as Promise<T>;
}

const worldSelect = get<HTMLSelectElement>("world");
const npcSelect = get<HTMLSelectElement>("npc");
const sessionMode = get<HTMLSelectElement>("session-mode");
const groupNpcOptions = get("group-npc-options");
const sessionForm = get<HTMLFormElement>("new-session");
const closeSession = get<HTMLButtonElement>("close-session");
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
const generationMode = get<HTMLSelectElement>("generation-mode");
const roundSpeaker = get<HTMLSelectElement>("round-speaker");
const generateSequential = get<HTMLButtonElement>("generate-sequential");
const closeRound = get<HTMLButtonElement>("close-round");
const playerObservers = get<HTMLFieldSetElement>("player-observers");
const npcObservers = get<HTMLFieldSetElement>("npc-observers");
const contextPreviewPanel = get<HTMLDetailsElement>("context-preview-panel");
const contextPreviewForm = get<HTMLFormElement>("context-preview-form");
const contextPreviewNpc = get<HTMLSelectElement>("context-preview-npc");
const contextPreviewRound = get<HTMLSelectElement>("context-preview-round");
const contextPreviewResult = get("context-preview-result");
const decisionPanel = get<HTMLDetailsElement>("decision-panel");
const decisionForm = get<HTMLFormElement>("decision-form");
const decisionNpc = get<HTMLSelectElement>("decision-npc");
const decisionRound = get<HTMLSelectElement>("decision-round");
const decisionKind = get<HTMLSelectElement>("decision-kind");
const decisionSaved = get<HTMLSelectElement>("decision-saved");
const decisionResult = get("decision-result");
const decisionStatus = get("decision-status");
const decisionMode = get<HTMLSelectElement>("decision-mode");
const decisionCatalog = get<HTMLSelectElement>("decision-catalog");
const decisionConfigDialog = get<HTMLDialogElement>("decision-config-dialog");
const decisionConfigForm = get<HTMLFormElement>("decision-config-form");
const decisionGrantForm = get<HTMLFormElement>("decision-grant-form");
const decisionConfigStatus = get("decision-config-status");
const nativeCatalog = get("decision-native-catalog");
const nativeQuestions = get<HTMLFieldSetElement>("decision-native-questions");
const decisionConfigAdapter = get<HTMLSelectElement>("decision-config-adapter");
const nativeConfigForm = get<HTMLFormElement>("decision-native-config-form");
const nativeGrantForm = get<HTMLFormElement>("decision-native-grant-form");

interface LivePreview {
  preview_id: string | null; projection: object; request: object | null;
  budget: { prompt_estimate: number | null; prompt_exact: number | null; output_cap: number | null };
  grant: DecisionGrant | null; ready: boolean; reasons: string[];
  questions?: { question_id: string; question_version: number }[];
}

interface DecisionGrant {
  id: string; state: string; remaining: Record<string, number>; reserved: Record<string, number>;
}

interface DecisionProfileStatus {
  profile: (Record<string, unknown> & { revision: string; budget_policy: Record<string, number> }) | null;
  grant: DecisionGrant | null; ready: boolean; reasons: string[]; credential_present: boolean;
}

let livePreview: LivePreview | null = null;
let confirmationId: string | null = null;
let liveConfiguration: DecisionProfileStatus | null = null;
let nativeConfiguration: DecisionProfileStatus | null = null;
let configRequest: AbortController | null = null;
let confirmNativeGrant: ((signal: AbortSignal) => Promise<DecisionProfileStatus>) | null = null;

interface DecisionListItem {
  id: string; created_at: string; kind: string; failed: boolean; mode?: "live" | "native";
}

interface DecisionSnapshot {
  id: string;
  question: { kind: string };
  projection: object;
  result: object | null;
  error: { code: string; stage: string } | null;
  value_source: string | null;
  latency_ms: number;
  usage: Record<string, number> | null;
  mode?: "live" | "native";
  answers?: Record<string, { result: object | null; error: string | null; value_source: string | null; native_evidence: object | null }>;
  provider_identity?: object;
  budget?: object;
  status?: "pending";
  stale?: boolean;
  adapter?: { model: string | null };
}

let worlds: World[] = [];
let sessions: SessionEntry[] = [];
let config: Config = { settings: null, key_available: {} };
let session: Session | null = null;
let authoritativeHistory = false;
let busy = false;
let approvalTurn: Turn | null = null;
let decisionRequest: AbortController | null = null;
let decisionQuestionId = "";

function worldFor(id: string) { return worlds.find(world => world.id === id); }
function npcFor(world: string, npc: string) { return worldFor(world)?.npcs.find(item => item.id === npc); }
function sessionPath() { return `/api/sessions/${session?.id}`; }
function historyPath(path: string, authoritative = authoritativeHistory) {
  return authoritative ? `${path}?view=authoritative` : path;
}

function openGroupRound() {
  return session?.mode === "group" ? session.rounds.find(round => round.state === "open") : undefined;
}

function previewOptions(select: HTMLSelectElement, options: [string, string][], preferred?: string) {
  if (select.options.length === options.length
      && options.every(([id, label], index) => select.options[index].value === id && select.options[index].text === label)) {
    return;
  }
  const current = select.value;
  select.replaceChildren(...options.map(([id, label]) => new Option(label, id)));
  select.value = options.some(([id]) => id === current) ? current : preferred ?? options[0]?.[0] ?? "";
}

function syncContextPreview(group: GroupSession | null) {
  contextPreviewPanel.hidden = !group || !authoritativeHistory;
  if (!group || !authoritativeHistory) {
    contextPreviewPanel.open = false;
    contextPreviewResult.replaceChildren();
    contextPreviewNpc.replaceChildren();
    contextPreviewRound.replaceChildren();
    return;
  }
  previewOptions(contextPreviewNpc, group.participants.filter(member => member.character_id !== "player")
    .map(member => [member.character_id, member.name]));
  previewOptions(contextPreviewRound, group.rounds.map(round => [round.id, `Round ${round.position + 1}`]),
    group.rounds.find(round => round.state === "open")?.id ?? group.rounds.at(-1)?.id);
  contextPreviewNpc.disabled = busy || !contextPreviewNpc.options.length;
  contextPreviewRound.disabled = busy || !contextPreviewRound.options.length;
  get<HTMLButtonElement>("context-preview-submit").disabled = busy || !contextPreviewNpc.value || !contextPreviewRound.value;
  get("context-preview-empty").hidden = !!contextPreviewRound.value;
}

function syncDecisionControls(group: GroupSession | null) {
  decisionPanel.hidden = !group || !authoritativeHistory;
  if (!group || !authoritativeHistory) return;
  const members: [string, string][] = group.participants.filter(member => member.character_id !== "player")
    .map(member => [member.character_id, member.name]);
  const rounds: [string, string][] = group.rounds.map(round => [round.id, `Round ${round.position + 1}`]);
  previewOptions(decisionNpc, members);
  previewOptions(decisionRound, rounds, openGroupRound()?.id ?? group.rounds.at(-1)?.id);
  const scoped = !!decisionNpc.value && !!decisionRound.value;
  const locked = busy || !!decisionRequest;
  const live = decisionMode.value !== "offline";
  const native = decisionMode.value === "native";
  get<HTMLButtonElement>("open-decision-config").disabled = locked;
  decisionMode.disabled = locked;
  decisionCatalog.disabled = locked;
  const offlineFields = get<HTMLFieldSetElement>("decision-offline-fields");
  offlineFields.hidden = live;
  offlineFields.disabled = live;
  get("decision-catalog-field").hidden = !live || native;
  nativeQuestions.hidden = !native;
  nativeQuestions.disabled = locked;
  decisionNpc.disabled = busy || !members.length;
  decisionRound.disabled = busy || !rounds.length;
  get("decision-empty").hidden = !!rounds.length;
  for (const id of ["decision-preview", "decision-evaluate", "decision-list", "decision-read"]) {
    get<HTMLButtonElement>(id).disabled = !scoped || locked || (id === "decision-read" && !decisionSaved.value);
  }
  if (live) {
    get<HTMLButtonElement>("decision-preview").disabled ||= native
      ? !nativeCatalog.querySelector("input:checked") : !decisionCatalog.value;
    get<HTMLButtonElement>("decision-evaluate").disabled ||= !livePreview?.preview_id;
  }
  get("decision-evaluate").textContent = live ? "Xác nhận đánh giá live" : "Đánh giá offline";
  get("decision-preview").textContent = live ? "Xem request và ngân sách" : "Xem Decision Context";
  decisionSaved.disabled = locked || !decisionSaved.options.length;
  const noul = decisionKind.value === "noul";
  get("decision-anchors").hidden = !noul;
  get("decision-options-field").hidden = noul;
  get("decision-options-help").hidden = noul;
  get("decision-options-label").textContent = decisionKind.value === "score" ? "Mức ordinal" : "Lựa chọn Decision";
  get<HTMLInputElement>("decision-zero").disabled = !noul;
  get<HTMLInputElement>("decision-one").disabled = !noul;
  get<HTMLTextAreaElement>("decision-options").required = !noul;
}

function resetDecisionResult() {
  decisionRequest?.abort();
  decisionRequest = null;
  livePreview = null;
  confirmationId = null;
  decisionSaved.replaceChildren();
  decisionResult.replaceChildren();
  showStatus(decisionStatus, "");
}

function clearDecisionInspector() {
  configRequest?.abort();
  configRequest = null;
  if (decisionConfigDialog.open) decisionConfigDialog.close();
  liveConfiguration = null;
  nativeConfiguration = null;
  decisionCatalog.replaceChildren();
  nativeCatalog.replaceChildren();
  resetDecisionResult();
  decisionForm.reset();
  decisionQuestionId = "";
  decisionNpc.replaceChildren();
  decisionRound.replaceChildren();
  decisionPanel.open = false;
  decisionPanel.hidden = true;
}

async function inspectDecision(action: "preview" | "evaluate" | "list" | "read") {
  if (busy || decisionRequest || !authoritativeHistory || session?.mode !== "group"
      || !decisionNpc.value || !decisionRound.value) return;
  const group = session;
  const npc = decisionNpc.value;
  const round = decisionRound.value;
  const live = decisionMode.value !== "offline";
  const native = decisionMode.value === "native";
  if (action === "evaluate" && live && !livePreview?.preview_id) return;
  const scope = `/api/sessions/${group.id}`;
  const roundPath = `${scope}/rounds/${round}`;
  const query = new URLSearchParams({ npc_id: npc, view: "authoritative" });
  const controller = new AbortController();
  decisionRequest = controller;
  const current = () => decisionRequest === controller && authoritativeHistory && session?.id === group.id;
  decisionResult.replaceChildren();
  showStatus(decisionStatus, "Đang đọc dữ liệu Decision…");
  syncDecisionControls(group);
  try {
    if (action === "preview" && live) {
      livePreview = null;
      confirmationId = null;
      const [question_id, version] = decisionCatalog.value.split("@");
      const questions = Array.from(nativeCatalog.querySelectorAll<HTMLInputElement>("input:checked"), input => {
        const [question_id, version] = input.value.split("@");
        return { question_id, question_version: Number(version) };
      });
      const preview = await api<LivePreview>(historyPath(roundPath + (native ? "/native-decision-preview" : "/live-decision-preview")),
        "POST", native ? { npc_id: npc, questions } : { npc_id: npc, question_id, question_version: Number(version) },
        controller.signal);
      if (current()) {
        livePreview = preview;
        confirmationId = preview.preview_id ? crypto.randomUUID() : null;
        const budget = preview.budget;
        decisionResult.append(decisionJson("Decision Context", preview.projection, false),
          decisionJson("Request đã loại credential", preview.request, false),
          decisionJson("Ngân sách còn lại", preview.grant?.remaining ?? null, false));
        if (native) {
          decisionResult.append(decisionJson("Câu hỏi đã chọn", preview.questions, false),
            decisionJson("Policy, byte thực và token ước lượng", budget, true));
          showStatus(decisionStatus, preview.ready ? "Native · xác nhận một request cho các câu hỏi đã chọn."
            : preview.reasons.join(", "), !preview.ready);
        } else showStatus(decisionStatus,
          "Prompt exact: " + (budget.prompt_exact ?? "chưa khả dụng") + " · Ước lượng: " + (budget.prompt_estimate ?? "—")
          + " · Output cap: " + (budget.output_cap ?? "—") + (preview.ready ? "" : " · " + preview.reasons.join(", ")),
          !preview.ready);
      }
    } else if (action === "preview") {
      const projection = await api<object>(`${roundPath}/decision-context?${query}`, "GET", undefined, controller.signal);
      if (current()) {
        decisionResult.append(decisionJson("Decision Context", projection, true));
        showStatus(decisionStatus, "");
      }
    } else if (action === "list") {
      const items = await api<DecisionListItem[]>(`${roundPath}/decisions?${query}`, "GET", undefined, controller.signal);
      if (current()) {
        decisionSaved.replaceChildren(...items.map(item => new Option(
          `${dateFormatter.format(new Date(item.created_at))} · ${item.mode === "native" ? "Native" : item.mode === "live" ? "Experimental" : "Offline"} · ${item.kind} · ${item.failed ? "Lỗi" : "Đạt"} · ${item.id.slice(0, 8)}`, item.id,
        )));
        showStatus(decisionStatus, items.length ? `${items.length} snapshot đã lưu.` : "Chưa có snapshot cho NPC và Round này.");
      }
    } else {
      const snapshot = action === "evaluate" && live
        ? await api<DecisionSnapshot>(historyPath(roundPath + (native ? "/native-decisions" : "/live-decisions")), "POST", {
            preview_id: livePreview?.preview_id, confirmation_id: confirmationId,
          }, controller.signal)
        : action === "read"
        ? await api<DecisionSnapshot>(`${scope}/decisions/${decisionSaved.value}?view=authoritative`, "GET", undefined, controller.signal)
        : await api<DecisionSnapshot>(`${roundPath}/decisions?view=authoritative`, "POST", decisionInput(npc), controller.signal);
      if (current()) {
        if (action === "evaluate" && live) livePreview = null;
        if (snapshot.status === "pending") {
          decisionSaved.prepend(new Option("Đang xử lý", snapshot.id));
          decisionSaved.value = snapshot.id;
          showStatus(decisionStatus, "Đang xử lý. Chọn Đọc snapshot để kiểm tra lại.");
          return;
        }
        if (snapshot.mode === "native") {
          decisionResult.append(decisionJson("Decision Context", snapshot.projection, false),
            decisionJson("Kết quả theo câu hỏi và native evidence", snapshot.answers, true),
            decisionJson("Usage và chi phí cấp request", snapshot.usage, true),
            decisionJson("Model và provider trả về", snapshot.provider_identity, false),
            decisionJson("Snapshot JSON đã lưu", snapshot, false));
          const failed = Object.values(snapshot.answers ?? {}).filter(answer => answer.error).length;
          showStatus(decisionStatus, `Native · ${snapshot.latency_ms ?? "—"} ms · ${failed} câu có lỗi`
            + (snapshot.error ? " · " + snapshot.error.code : "") + (snapshot.stale ? " · Context đã thay đổi" : ""),
            !!snapshot.error || failed > 0);
          if (action === "evaluate") {
            decisionSaved.prepend(new Option(`Vừa lưu · Native · ${snapshot.id.slice(0, 8)}`, snapshot.id));
            decisionSaved.value = snapshot.id;
          }
          return;
        }
        decisionResult.append(
          decisionJson("Decision Context", snapshot.projection, false),
          decisionJson("Kết quả Decision", snapshot.result ?? snapshot.error, true),
          decisionJson("Snapshot JSON đã lưu", snapshot, false),
        );
        const source = snapshot.value_source === "ordinal" ? "thang thứ tự (ordinal)"
          : snapshot.mode === "live" ? "điểm do model gán (model-assigned score)" : "điểm do fixture gán";
        const metadata = (snapshot.mode === "live" ? "Live Model · " + snapshot.adapter?.model : "Fixture offline")
          + " · " + (snapshot.latency_ms ?? "—") + " ms · " + (snapshot.usage ? "Có usage" : "Chưa có usage")
          + (snapshot.stale ? " · Context đã thay đổi" : "");
        showStatus(decisionStatus, snapshot.error
          ? `${metadata} · Lỗi ${snapshot.error.code}` : `${metadata} · ${source}`, !!snapshot.error);
        if (action === "evaluate") {
          decisionSaved.prepend(new Option(`Vừa lưu · ${snapshot.question.kind} · ${snapshot.id.slice(0, 8)}`, snapshot.id));
          decisionSaved.value = snapshot.id;
        }
      }
    }
  } catch (error) {
    if (current()) showStatus(decisionStatus, errorMessage(error), true);
  } finally {
    if (current()) {
      decisionRequest = null;
      syncDecisionControls(session?.mode === "group" ? session : null);
    }
  }
}

function decisionInput(npc_id: string) {
  const kind = decisionKind.value;
  decisionQuestionId ||= crypto.randomUUID();
  const question = { question_id: decisionQuestionId, kind, text: get<HTMLTextAreaElement>("decision-question").value };
  const fixture = get<HTMLSelectElement>("decision-fixture").value;
  if (kind === "noul") {
    return { npc_id, fixture, question: { ...question, zero_label: get<HTMLInputElement>("decision-zero").value,
      one_label: get<HTMLInputElement>("decision-one").value } };
  }
  const options = get<HTMLTextAreaElement>("decision-options").value.split("\n").filter(line => line.trim()).map(line => {
    const delimiter = line.indexOf(":");
    if (delimiter < 1) throw new Error("Nhập mỗi mục theo dạng ID: mô tả.");
    return { id: line.slice(0, delimiter).trim(), label: line.slice(delimiter + 1).trim() };
  });
  return { npc_id, fixture, question: { ...question, [kind === "choice" ? "choices" : "levels"]: options } };
}

const decisionPolicyFields = ["per_input_prompt_tokens", "per_input_completion_tokens", "max_dispatches",
  "total_prompt_tokens", "total_completion_tokens"];

function renderDecisionConfiguration(value: DecisionProfileStatus, fill = false) {
  if (decisionConfigAdapter.value === "native") {
    nativeConfiguration = value;
    const profile = value.profile;
    if (fill) {
      nativeConfigForm.reset();
      nativeGrantForm.reset();
      for (const [name, data] of Object.entries({ ...profile, ...profile?.budget_policy })) {
        const field = nativeConfigForm.elements.namedItem(name) as HTMLInputElement | HTMLSelectElement | null;
        if (!field || name === "route_approved") continue;
        if (field instanceof HTMLInputElement && field.type === "checkbox") field.checked = data === true;
        else field.value = Array.isArray(data) ? data.join(", ") : String(data);
      }
    }
    const issue = get<HTMLButtonElement>("issue-native-grant");
    issue.disabled = !profile?.enabled || !profile?.route_approved || value.reasons.includes("hard_token_limit_unavailable");
    issue.textContent = value.grant ? "Thay thế ngân sách" : "Cấp ngân sách";
    get<HTMLButtonElement>("revoke-native-grant").disabled = !value.grant;
    const remaining = value.grant?.remaining;
    const budget = remaining
      ? `Grant ${value.grant?.state} · còn ${remaining.max_dispatches} request, ${remaining.total_questions} câu, ${remaining.total_body_bytes} byte · ID ${value.grant?.id}`
      : "Chưa cấp ngân sách";
    showStatus(decisionConfigStatus, (value.ready ? "Sẵn sàng preview theo policy managed" : value.reasons.join(", "))
      + " · Credential Decision: " + (value.credential_present ? "đã có" : "chưa có")
      + " · data_collection: " + (profile?.data_collection ?? "deny") + " · " + budget);
    return;
  }
  liveConfiguration = value;
  const profile = value.profile;
  if (fill) {
    decisionConfigForm.reset();
    for (const [name, data] of Object.entries({ ...profile, ...profile?.budget_policy })) {
      const field = decisionConfigForm.elements.namedItem(name) as HTMLInputElement | HTMLSelectElement | null;
      if (!field) continue;
      if (field instanceof HTMLInputElement && field.type === "checkbox") field.checked = data === true;
      else field.value = String(data);
    }
    decisionGrantForm.reset();
  }
  const issue = get<HTMLButtonElement>("issue-decision-grant");
  issue.disabled = !profile;
  issue.textContent = value.grant ? "Thay thế ngân sách" : "Cấp ngân sách";
  get<HTMLButtonElement>("revoke-decision-grant").disabled = !value.grant;
  const remaining = value.grant?.remaining;
  const budget = remaining
    ? "Grant " + value.grant?.state + " · còn " + remaining.max_dispatches + " request, "
        + remaining.total_prompt_tokens + " prompt, " + remaining.total_completion_tokens + " completion token"
    : "Chưa cấp ngân sách";
  showStatus(decisionConfigStatus,
    (value.ready ? "Cấu hình sẵn sàng; cần kiểm tra exact token trên preview" : value.reasons.join(", "))
    + " · Credential Decision: " + (value.credential_present ? "đã có" : "chưa có hoặc endpoint không cần")
    + " · " + budget);
}

async function decisionConfigAction(action: (signal: AbortSignal) => Promise<DecisionProfileStatus>, fill = false) {
  if (!authoritativeHistory || configRequest) return;
  const controller = new AbortController();
  configRequest = controller;
  const dialogs = [decisionConfigForm, decisionGrantForm, nativeConfigForm, nativeGrantForm, decisionConfigAdapter];
  dialogs.forEach(form => form.inert = true);
  try {
    const value = await action(controller.signal);
    if (configRequest === controller && authoritativeHistory && decisionConfigDialog.open) {
      renderDecisionConfiguration(value, fill);
      resetDecisionResult();
      syncDecisionControls(session?.mode === "group" ? session : null);
    }
  } catch (error) {
    if (configRequest === controller) showStatus(decisionConfigStatus, errorMessage(error), true);
  } finally {
    if (configRequest === controller) {
      configRequest = null;
      dialogs.forEach(form => form.inert = false);
    }
  }
}

get<HTMLButtonElement>("open-decision-config").onclick = () => {
  if (!authoritativeHistory) return;
  decisionConfigAdapter.value = decisionMode.value === "live" ? "live" : "native";
  decisionConfigDialog.showModal();
  loadDecisionConfiguration();
};

function loadDecisionConfiguration() {
  const native = decisionConfigAdapter.value === "native";
  decisionConfigForm.hidden = decisionGrantForm.hidden = native;
  nativeConfigForm.hidden = nativeGrantForm.hidden = !native;
  showStatus(decisionConfigStatus, "Đang đọc cấu hình Decision…");
  void decisionConfigAction(signal => api<DecisionProfileStatus>(historyPath(native ? "/api/decision-native-inference" : "/api/decision-inference"),
    "GET", undefined, signal), true);
}
decisionConfigAdapter.onchange = loadDecisionConfiguration;
decisionConfigDialog.addEventListener("close", () => {
  clearNativeGrantConfirmation();
  configRequest?.abort();
  configRequest = null;
  decisionConfigForm.inert = false;
  decisionGrantForm.inert = false;
  nativeConfigForm.inert = false;
  nativeGrantForm.inert = false;
  decisionConfigAdapter.inert = false;
});
const nativeLimitFields = ["max_dispatches", "total_questions", "total_body_bytes"];
const nativeGrantPath = "/api/decision-native-grant";
const nativeProfilePath = "/api/decision-native-inference";
const nativeGrantConfirmation = get<HTMLFieldSetElement>("native-grant-confirmation");

function clearNativeGrantConfirmation() {
  if (!confirmNativeGrant) return;
  confirmNativeGrant = null;
  nativeGrantConfirmation.hidden = true;
  nativeConfigForm.inert = nativeGrantForm.inert = decisionConfigAdapter.inert = false;
}

function reviewNativeGrant(revoke: boolean) {
  const profile = nativeConfiguration?.profile;
  const grant = nativeConfiguration?.grant;
  if (!authoritativeHistory || !profile || configRequest || confirmNativeGrant || (revoke && !grant)) return;
  const fields = new FormData(nativeGrantForm);
  const limits = Object.fromEntries(nativeLimitFields.map(name => [name, revoke && grant
    ? grant.remaining[name] + grant.reserved[name] : Number(fields.get(name))]));
  get("native-grant-action").textContent = revoke ? "Thu hồi grant native" : grant ? "Thay thế grant native" : "Cấp grant native";
  get("native-grant-summary").textContent =
    `Provider ${profile.provider_slug} · Model ${profile.model} · Profile revision ${profile.revision} · `
    + `${limits.max_dispatches} request, ${limits.total_questions} câu, ${limits.total_body_bytes} byte tổng, `
    + `${profile.budget_policy.max_body_bytes} byte mỗi request.`;
  confirmNativeGrant = async signal => {
    if (revoke && grant) {
      await request(historyPath(`${nativeGrantPath}/${grant.id}`), "DELETE", undefined, signal);
    } else {
      await request(historyPath(nativeGrantPath), "POST", {
        ...limits, profile_revision: profile.revision, expected_grant_id: grant?.id ?? null, mode: "managed",
      }, signal);
    }
    resetDecisionResult();
    return api<DecisionProfileStatus>(historyPath(nativeProfilePath), "GET", undefined, signal);
  };
  nativeConfigForm.inert = nativeGrantForm.inert = decisionConfigAdapter.inert = true;
  nativeGrantConfirmation.hidden = false;
  get<HTMLButtonElement>("cancel-native-grant").focus();
}

get<HTMLButtonElement>("cancel-native-grant").onclick = () => {
  clearNativeGrantConfirmation();
  showStatus(decisionConfigStatus, "Đã hủy thao tác với grant native.");
};

get<HTMLButtonElement>("confirm-native-grant").onclick = () => {
  const action = confirmNativeGrant;
  if (!action || configRequest) return;
  clearNativeGrantConfirmation();
  showStatus(decisionConfigStatus, "Đang cập nhật grant native.");
  void decisionConfigAction(action);
};

nativeConfigForm.onsubmit = event => {
  event.preventDefault();
  const data = new FormData(nativeConfigForm);
  const limits = Object.fromEntries(nativeLimitFields.map(name => [name, Number(data.get(name))]));
  const payload = {
    enabled: data.has("enabled"), model: data.get("model"), provider_slug: data.get("provider_slug"),
    returned_models: String(data.get("returned_models")).split(",").map(value => value.trim()).filter(Boolean),
    returned_provider: data.get("returned_provider"), data_collection: data.get("data_collection"),
    route_approved: data.has("route_approved"), timeout_ms: Number(data.get("timeout_ms")),
    budget_policy: { ...limits, max_body_bytes: Number(data.get("max_body_bytes")), mode: data.get("mode") },
    expected_revision: nativeConfiguration?.profile?.revision ?? null,
  };
  void decisionConfigAction(signal => api<DecisionProfileStatus>(historyPath("/api/decision-native-inference"), "PUT", payload, signal), true);
};
nativeGrantForm.onsubmit = event => {
  event.preventDefault();
  reviewNativeGrant(false);
};
get<HTMLButtonElement>("revoke-native-grant").onclick = () => reviewNativeGrant(true);
decisionConfigForm.onsubmit = event => {
  event.preventDefault();
  const data = new FormData(decisionConfigForm);
  const budget_policy = Object.fromEntries(decisionPolicyFields.map(name => [name, Number(data.get(name))]));
  const profile = {
    enabled: data.has("enabled"), provider: data.get("provider"), base_url: data.get("base_url"),
    model: data.get("model"), context_window: Number(data.get("context_window")),
    max_output_tokens: Number(data.get("max_output_tokens")), temperature: Number(data.get("temperature")),
    timeout_ms: Number(data.get("timeout_ms")), credential_mode: data.get("credential_mode"),
    thinking: "off", structured_output: "json_schema", budget_policy,
    expected_revision: liveConfiguration?.profile?.revision ?? null,
  };
  void decisionConfigAction(signal => api<DecisionProfileStatus>(historyPath("/api/decision-inference"), "PUT", profile, signal));
};
decisionGrantForm.onsubmit = event => {
  event.preventDefault();
  const profile = liveConfiguration?.profile;
  const grant = liveConfiguration?.grant;
  if (!authoritativeHistory || !profile || !window.confirm(grant ? "Thay thế grant Decision hiện tại?" : "Cấp grant Decision mới?")) return;
  const data = new FormData(decisionGrantForm);
  const limits = Object.fromEntries(decisionPolicyFields.slice(2).map(name => [name, Number(data.get(name))]));
  void decisionConfigAction(async signal => {
    await api(historyPath("/api/decision-grant"), "POST", {
      ...limits, profile_revision: profile.revision, expected_grant_id: grant?.id ?? null,
    }, signal);
    return api<DecisionProfileStatus>(historyPath("/api/decision-inference"), "GET", undefined, signal);
  });
};
get<HTMLButtonElement>("revoke-decision-grant").onclick = () => {
  const grant = liveConfiguration?.grant;
  if (!authoritativeHistory || !grant || !window.confirm("Thu hồi grant Decision hiện tại?")) return;
  void decisionConfigAction(async signal => {
    await request(historyPath("/api/decision-grant/" + grant.id), "DELETE", undefined, signal);
    return api<DecisionProfileStatus>(historyPath("/api/decision-inference"), "GET", undefined, signal);
  });
};

decisionMode.onchange = async () => {
  resetDecisionResult();
  if (!authoritativeHistory || session?.mode !== "group") return;
  syncDecisionControls(session);
  if (decisionMode.value === "offline") return;
  const native = decisionMode.value === "native";
  const id = session.id;
  const controller = new AbortController();
  decisionRequest = controller;
  const current = () => decisionRequest === controller && authoritativeHistory && session?.id === id;
  try {
    const [catalog, profile] = await Promise.all([
      api<{kind: string; text: string; question_id: string; question_version: number}[]>(
        historyPath("/api/decision-questions"), "GET", undefined, controller.signal),
      api<DecisionProfileStatus>(historyPath(native ? "/api/decision-native-inference" : "/api/decision-inference"),
        "GET", undefined, controller.signal),
    ]);
    if (!current()) return;
    decisionCatalog.replaceChildren(...catalog.map(item => new Option(item.kind + " · " + item.text,
      item.question_id + "@" + item.question_version)));
    nativeCatalog.replaceChildren(...catalog.map(item => {
      const label = element("label", "");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = item.question_id + "@" + item.question_version;
      label.append(checkbox, " " + item.kind + " · " + item.text);
      return label;
    }));
    showStatus(decisionStatus, profile.ready ? "Xem request và ngân sách trước khi xác nhận."
      : "Live chưa sẵn sàng · " + profile.reasons.join(", "), !profile.ready);
  } catch (error) {
    if (current()) showStatus(decisionStatus, errorMessage(error), true);
  } finally {
    if (current()) {
      decisionRequest = null;
      syncDecisionControls(session?.mode === "group" ? session : null);
    }
  }
};
decisionCatalog.onchange = nativeCatalog.onchange = () => {
  resetDecisionResult();
  syncDecisionControls(session?.mode === "group" ? session : null);
};

function decisionJson(label: string, value: unknown, open: boolean) {
  const detail = element("details", "", "context-layer");
  detail.open = open;
  const content = element("pre", JSON.stringify(value, null, 2));
  content.tabIndex = 0;
  detail.append(element("summary", label), content);
  return detail;
}

type SchedulerMode = "mock" | "live_authorized";

interface SchedulerOutcome {
  id?: string;
  status: "PAUSED" | "NO_ELIGIBLE_NPC" | "VOLUNTARY_SILENCE" | "SPEAKER_SELECTED";
  speaker_id?: string | null;
  reason?: string | null;
  execution_mode?: SchedulerMode;
}
interface SchedulerPreview {
  preview_id: string | null;
  status: SchedulerOutcome["status"];
  reasons: string[];
  execution_mode?: SchedulerMode;
  budget?: { max_dispatches: number; total_questions: number; total_body_bytes: number };
}

const schedulerPanel = get<HTMLDetailsElement>("scheduler-panel");
const schedulerRound = get<HTMLSelectElement>("scheduler-round");
const schedulerEvent = get<HTMLSelectElement>("scheduler-event");
const schedulerStatus = get("scheduler-status");
const schedulerResult = get("scheduler-result");
const schedulerPreviewButton = get<HTMLButtonElement>("scheduler-preview");
const schedulerConfirmButton = get<HTMLButtonElement>("scheduler-confirm");
const schedulerReadButton = get<HTMLButtonElement>("scheduler-read");
const schedulerCopyButton = get<HTMLButtonElement>("scheduler-copy");
let schedulerPreview: { scope: string; id: string; confirmation: string; mode: SchedulerMode } | null = null;
let schedulerEvidence: SchedulerOutcome | null = null;

function schedulerModeLabel(mode: SchedulerMode) {
  return mode === "live_authorized" ? "Live được cấp phép" : "Mock";
}

function schedulerScope() {
  return authoritativeHistory && session?.mode === "group" && schedulerRound.value && schedulerEvent.value
    ? `${sessionPath()}/rounds/${schedulerRound.value}/events/${schedulerEvent.value}/scheduler` : "";
}

function clearSchedulerResult() {
  schedulerPreview = null;
  schedulerEvidence = null;
  schedulerResult.replaceChildren();
  schedulerPreviewButton.textContent = "Xem trước đánh giá";
  showStatus(schedulerStatus, "");
}

function syncSchedulerControls(group: GroupSession | null) {
  schedulerPanel.hidden = !group || !authoritativeHistory;
  if (!group || !authoritativeHistory) {
    clearSchedulerResult();
    schedulerPanel.open = false;
    schedulerRound.replaceChildren();
    schedulerEvent.replaceChildren();
    return;
  }
  const rounds = group.rounds.filter(round => round.generation_mode === "sequential" && round.events.length);
  previewOptions(schedulerRound, rounds.map(round => [round.id, `Round ${round.position + 1}`]),
    openGroupRound()?.id ?? rounds.at(-1)?.id);
  const round = rounds.find(item => item.id === schedulerRound.value);
  const events = round?.events ?? [];
  previewOptions(schedulerEvent, events.map(event => [
    event.id, `${event.sequence + 1} · ${group.participants.find(member => member.character_id === event.speaker_id)?.name ?? event.speaker_id}`,
  ]), events.at(-1)?.id);
  const scope = schedulerScope();
  schedulerRound.disabled = busy || !rounds.length;
  schedulerEvent.disabled = busy || !events.length;
  schedulerPreviewButton.disabled = busy || !scope || round?.state !== "open" || group.context_mode !== "isolated";
  schedulerConfirmButton.disabled = schedulerPreviewButton.disabled || schedulerPreview?.scope !== scope;
  const mode = schedulerPreview?.scope === scope ? schedulerPreview.mode : null;
  schedulerConfirmButton.textContent = mode === "live_authorized" ? "Xác nhận gọi provider live"
    : mode === "mock" ? "Xác nhận chạy mock" : "Xác nhận đánh giá";
  schedulerReadButton.disabled = busy || !scope;
  schedulerCopyButton.disabled = busy || !scope || !schedulerEvidence?.id;
}

function showSchedulerOutcome(outcome: SchedulerOutcome) {
  schedulerEvidence = outcome;
  const mode = outcome.execution_mode ?? (outcome.id ? "mock" : null);
  const description = [mode && schedulerModeLabel(mode), outcome.status, outcome.speaker_id, outcome.reason]
    .filter(Boolean).join(" · ");
  showStatus(schedulerStatus, description, outcome.status === "PAUSED");
  schedulerResult.replaceChildren(decisionJson("Bằng chứng Scheduler", outcome, true));
  schedulerPreviewButton.textContent = mode === "mock" && outcome.status === "PAUSED"
    ? "Xem trước thử lại" : "Xem trước đánh giá";
}

function schedulerAction(action: "read" | "preview" | "confirm") {
  const scope = schedulerScope();
  if (!scope) return;
  void withBusy(async () => {
    try {
      if (action === "read") {
        const saved = await api<{
          available: boolean; outcome: SchedulerOutcome | null; execution_mode?: SchedulerMode; reason?: string;
        }>(historyPath(scope));
        if (saved.outcome) showSchedulerOutcome(saved.outcome);
        else if (saved.available && saved.execution_mode) {
          showStatus(schedulerStatus, `${schedulerModeLabel(saved.execution_mode)} · Chưa có kết quả.`);
        } else {
          showStatus(schedulerStatus, saved.reason ?? "Scheduler cần runtime mock hoặc giấy phép live.");
        }
      } else if (action === "preview") {
        schedulerPreview = null;
        const proof = await api<SchedulerPreview>(historyPath(scope + "/preview"), "POST");
        const mode = proof.execution_mode;
        if (proof.preview_id && mode) {
          schedulerPreview = { scope, id: proof.preview_id, confirmation: crypto.randomUUID(), mode };
        }
        const budget = proof.budget;
        const label = mode ? schedulerModeLabel(mode) : null;
        showStatus(schedulerStatus, proof.preview_id && budget
          ? `${label} · ${budget.max_dispatches} request · ${budget.total_questions} câu · ${budget.total_body_bytes} byte`
          : [label, proof.status, ...proof.reasons].filter(Boolean).join(" · "), !proof.preview_id);
        schedulerResult.replaceChildren(decisionJson("Kế hoạch đánh giá", proof, true));
      } else if (schedulerPreview?.scope === scope) {
        const outcome = await api<SchedulerOutcome>(historyPath(scope + "/confirm"), "POST", {
          preview_id: schedulerPreview.id, confirmation_id: schedulerPreview.confirmation,
        });
        schedulerPreview = null;
        showSchedulerOutcome(outcome);
        if (outcome.status === "SPEAKER_SELECTED") {
          session = await api<GroupSession>(historyPath(sessionPath()));
          renderHistory();
        }
      }
    } catch (error) {
      showStatus(schedulerStatus, errorMessage(error), true);
    }
  });
}

schedulerRound.onchange = schedulerEvent.onchange = () => {
  clearSchedulerResult();
  syncSchedulerControls(session?.mode === "group" ? session : null);
  schedulerAction("read");
};
schedulerReadButton.onclick = () => schedulerAction("read");
schedulerPreviewButton.onclick = () => schedulerAction("preview");
schedulerConfirmButton.onclick = () => schedulerAction("confirm");
schedulerCopyButton.onclick = async () => {
  if (!schedulerEvidence?.id || !schedulerScope()) return;
  try {
    await navigator.clipboard.writeText(JSON.stringify(schedulerEvidence, null, 2));
    if (schedulerScope()) showStatus(schedulerStatus, "Đã sao chép bằng chứng.");
  } catch (error) {
    if (schedulerScope()) showStatus(schedulerStatus, errorMessage(error), true);
  }
};

function syncControls() {
  for (const control of document.querySelectorAll<HTMLButtonElement | HTMLTextAreaElement>(
    "#context-form button, #context-form textarea, #group-cards textarea, #group-cards button",
  )) {
    control.disabled = busy;
  }
  characterCard.disabled = busy || session?.mode === "group";
  for (const control of sessionForm.querySelectorAll<HTMLInputElement | HTMLButtonElement | HTMLSelectElement>("button, select, input")) {
    control.disabled = busy || worlds.length === 0;
  }
  npcSelect.disabled ||= sessionMode.value === "group";
  for (const control of document.querySelectorAll<HTMLButtonElement>(".session-button, .approve, .generation-inspect")) {
    control.disabled = busy;
  }
  get<HTMLButtonElement>("open-config").disabled = busy;
  closeSession.disabled = busy;
  const solo = session?.mode === "group" ? null : session;
  const group = session?.mode === "group" ? session : null;
  syncContextPreview(group);
  syncDecisionControls(group);
  syncSchedulerControls(group);
  const sequential = group?.generation_mode === "sequential";
  const isolated = group?.context_mode === "isolated";
  const open = sequential ? openGroupRound() : undefined;
  const restricted = !!group?.visibility_restricted;
  const historyToggle = get<HTMLInputElement>("authoritative-history");
  if (!busy) historyToggle.checked = authoritativeHistory;
  historyToggle.disabled = busy;
  get("history-view-description").textContent = authoritativeHistory
    ? "Debug · Hiển thị cả Event người chơi không quan sát."
    : "Góc nhìn người chơi.";
  get("visibility-block").hidden = !restricted || isolated;
  generationMode.value = isolated ? "isolated" : group?.generation_mode ?? "batch";
  generationMode.disabled = busy || !!open;
  get("generation-mode-field").hidden = !group;
  get("sequential-controls").hidden = !open;
  const roundStatus = get("round-status");
  roundStatus.hidden = !sequential;
  roundStatus.textContent = open ? `Round ${open.position + 1} đang mở · ${open.api_calls} lần gọi API (toàn Round)`
    : "Chưa có Round mở.";
  get("send-message").hidden = !!open;
  send.textContent = sequential ? "Mở Round" : "Gửi lượt";
  send.disabled = busy || !session || !!open || (!sequential && (!config.settings || restricted));
  regenerate.disabled = send.disabled || !solo?.turns.length;
  message.disabled = busy || !session;
  roundSpeaker.disabled = busy;
  playerObservers.hidden = !isolated || !!open;
  npcObservers.hidden = !isolated || !open;
  syncObservers(playerObservers, "player");
  syncObservers(npcObservers, roundSpeaker.value);
  generateSequential.disabled = busy || !open || !roundSpeaker.value || !config.settings || (restricted && !isolated);
  closeRound.disabled = busy || !open;
}

function syncObservers(field: HTMLFieldSetElement, speakerId: string) {
  for (const checkbox of field.querySelectorAll<HTMLInputElement>("input")) {
    const speaker = checkbox.value === speakerId;
    if (speaker) checkbox.checked = true;
    checkbox.disabled = busy || speaker;
  }
}

function observerIds(field: HTMLFieldSetElement) {
  return Array.from(field.querySelectorAll<HTMLInputElement>("input:checked"), checkbox => checkbox.value);
}

function renderNpcs() {
  const world = worldFor(worldSelect.value);
  get("world-summary").textContent = world?.summary ?? "";
  const npcs = world?.npcs ?? [];
  npcSelect.replaceChildren(...npcs.map(npc => new Option(npc.name, npc.id)));
  groupNpcOptions.replaceChildren(...npcs.map(npc => {
    const label = element("label", "", "check");
    const checkbox = element("input");
    checkbox.type = "checkbox";
    checkbox.value = npc.id;
    label.append(checkbox, document.createTextNode(npc.name));
    return label;
  }));
  renderNpcSummary();
}

function renderSessionMode() {
  const group = sessionMode.value === "group";
  get("solo-character").hidden = group;
  get("npc-summary").hidden = group;
  get("group-characters").hidden = !group;
  syncControls();
}

function renderNpcSummary() {
  get("npc-summary").textContent = npcFor(worldSelect.value, npcSelect.value)?.summary ?? "";
}

function renderSessions() {
  const list = get("sessions");
  list.replaceChildren();
  if (!sessions.length) list.append(element("p", "Chưa có phiên.", "muted"));
  for (const item of sessions) {
    const name = item.mode === "group" ? `Phiên nhóm · ${item.npc_count} NPC`
      : npcFor(item.world_id, item.npc_id)?.name ?? item.npc_id;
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
  const layers: InspectorLayer[] = [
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
  renderInspector(payload, budget, layers, turn,
    turn?.raw_response.finish_reason === "length" ? ["Provider đã chạm giới hạn output."] : []);
}

function inspectGroup(payload: object, budget: Budget, snapshot: GroupContextSnapshot, summary?: GenerationSummary) {
  const { sources, protocol, roster, history, user_input, current_round, selected_speaker_id } = snapshot;
  const text = (name: string, content: string): InspectorLayer => ({ name, messages: [{ role: "", content }] });
  const layers: InspectorLayer[] = [
    text("Group System Prompt", sources.system_prompt),
    text(current_round ? "Sequential Protocol" : "Batch Protocol", protocol),
    { name: "Character Cards", messages: roster.map(npc => ({
      role: `${npc.name} (${npc.speaker_id})`, content: npc.card,
    })) },
    text("User Persona", sources.user_persona),
    text("World Context", sources.world_context),
    text("Scenario", sources.scenario),
    { name: "Event History", messages: history.flatMap(round => round.events.map(event => ({
      role: `Round ${round.position + 1} · ${event.speaker_id}`, content: event.content,
    }))) },
    text("Current User Input", user_input),
  ];
  if (current_round && selected_speaker_id) {
    layers.push({ name: "Micro-turn đã commit trong Round hiện tại",
      messages: current_round.events.slice(1).map(event => ({ role: event.speaker_id, content: event.content })) });
    layers.push(text("NPC được chọn", selected_speaker_id));
  }
  const metrics = summary ? [
    `Lần gọi API: ${summary.api_calls}`, `Micro-turn: ${summary.micro_turn_count}`,
    `Model yêu cầu: ${summary.requested_model}`,
  ] : [];
  renderInspector(payload, budget, layers, summary && { ...summary, model: summary.returned_model ?? null }, metrics);
}

function renderInspector(
  payload: object, budget: Budget, layers: InspectorLayer[],
  turn?: Pick<Turn, "latency_ms" | "usage" | "model">, metrics: string[] = [],
) {
  const encoder = new TextEncoder();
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
    ...metrics,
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
  }
  requestMeta.textContent = details.join(" · ");
  requestBody.textContent = JSON.stringify(payload, null, 2);
  requestJson.hidden = false;
  get("generation-output").hidden = true;
  get("generation-output-body").textContent = "";
}

function textMessage(author: string, text: string, className = "") {
  const article = element("article", "", `message ${className}`);
  article.append(element("strong", author), element("p", text));
  return article;
}

function renderHistory() {
  history.replaceChildren();
  const npcName = session && (session.mode === "group" ? "Phiên nhóm"
    : npcFor(session.world_id, session.npc_id)?.name ?? session.npc_id);
  get("thread-title").textContent = npcName || "Playtest nhập vai";
  get("thread-subtitle").textContent = session
    ? worldFor(session.world_id)?.name ?? "" : "Chọn một nhân vật để bắt đầu.";
  if (!session) {
    history.append(element("p", "Hội thoại của phiên sẽ hiện ở đây.", "muted"));
    return;
  }
  if (session.mode === "group") {
    renderGroupHistory(session);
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

function renderGroupHistory(group: GroupSession) {
  if (group.context.scenario) history.append(element("p", group.context.scenario, "opening muted"));
  if (!group.rounds.length) history.append(element("p", "Chưa có sự kiện trong phiên.", "muted"));
  const names = new Map(group.participants.map(member => [member.character_id, member.name]));
  for (const round of group.rounds) {
    const section = element("section", "", "event-round");
    section.append(element("h2", `Round ${round.position + 1}`));
    const generations = round.generations ?? [];
    const sequential = round.generation_mode === "sequential";
    const byId = new Map(generations.map(item => [item.id, item]));
    if (sequential) {
      const totals: Record<string, number> = {};
      const reporterCounts: Record<string, number> = {};
      let latency = 0;
      for (const generation of generations) {
        latency += generation.latency_ms;
        for (const [field, number] of Object.entries(generation.usage ?? {})) {
          totals[field] = (totals[field] ?? 0) + number;
          reporterCounts[field] = (reporterCounts[field] ?? 0) + 1;
        }
      }
      const state = round.state === "open" ? "Đang mở" : "Đã đóng";
      const totalsText = usageText(totals, reporterCounts, generations.length);
      const generationScope = authoritativeHistory
        ? `Tất cả ${generations.length} Generation đã lưu`
        : `${generations.length} Generation người chơi quan sát được`;
      section.append(element("p",
        `${state} · ${round.api_calls} lần gọi API (toàn Round) · ${generationScope} · Tổng latency: ${latency} ms · ${totalsText}`,
        "round-metrics muted"));
    }
    for (const event of round.events) {
      const article = textMessage(
        names.get(event.speaker_id) ?? event.speaker_id,
        event.content,
        event.speaker_id === "player" ? "user" : "",
      );
      if (authoritativeHistory && event.observer_ids) {
        const namesObserved = event.observer_ids.map(id => names.get(id) ?? id);
        article.append(element("p", `Người quan sát: ${namesObserved.join(", ")}`, "muted"));
      }
      const generation = event.generation_id && byId.get(event.generation_id);
      if (generation) {
        article.append(element("p", `Độ trễ ${generation.latency_ms} ms · ${usageText(generation.usage)}`, "muted"));
        if (generation.context_mode !== "isolated" || authoritativeHistory) {
          article.append(generationButton(generation.id));
        }
      }
      section.append(article);
    }
    if (!sequential && round.generation_id) section.append(generationButton(round.generation_id));
    history.append(section);
  }
}

function usageText(usage: Record<string, number> | null, counts?: Record<string, number>, generations = 0) {
  const fields = [
    ["prompt_tokens", "Prompt"], ["completion_tokens", "Completion"],
    ["reasoning_tokens", "Reasoning"], ["total_tokens", "Tổng token"],
  ];
  const labels = fields.flatMap(([field, label]) => {
    const value = usage?.[field];
    if (value === undefined) return [];
    const count = counts?.[field] ?? generations;
    return [`${label}: ${value.toLocaleString("vi-VN")}${count < generations ? ` (${count}/${generations} lần sinh)` : ""}`];
  });
  return labels.join(" · ") || (counts && !generations ? "Chưa có usage đã lưu." : "Provider chưa báo usage.");
}

function generationButton(generationId: string) {
  const actions = element("div", "", "message-actions");
  const view = element("button", "Xem lần sinh", "text-button generation-inspect");
  view.type = "button";
  view.onclick = () => void withBusy(async () => {
    const snapshot = await api<GenerationSnapshot>(historyPath(`${sessionPath()}/generations/${generationId}`));
    inspectGroupRequest(snapshot.request, snapshot.budget, snapshot.context, snapshot, snapshot.event);
    get("generation-output-body").textContent = snapshot.raw_visible_output;
    get("generation-output").hidden = false;
    get<HTMLDetailsElement>("request-panel").open = true;
    requestMeta.tabIndex = -1;
    requestMeta.focus();
  });
  actions.append(view);
  return actions;
}

function renderParticipants(group: GroupSession | null) {
  get("group-roster").hidden = !group;
  get("group-card-panel").hidden = !group;
  const roster = get("participants");
  const cards = get("group-cards");
  roster.replaceChildren();
  cards.replaceChildren();
  roundSpeaker.replaceChildren(...(group?.participants ?? [])
    .filter(member => member.character_id !== "player")
    .map(member => new Option(member.name, member.character_id)));
  for (const field of [playerObservers, npcObservers]) {
    field.querySelector(".observer-options")?.replaceChildren(...(group?.participants ?? []).map(member => {
      const label = element("label", "", "check");
      const checkbox = element("input");
      checkbox.type = "checkbox";
      checkbox.value = member.character_id;
      checkbox.checked = true;
      label.append(checkbox, document.createTextNode(member.name));
      return label;
    }));
  }
  for (const member of group?.participants ?? []) {
    const player = member.character_id === "player";
    roster.append(element("li", player ? `${member.name} (người chơi)` : member.name, "muted"));
    if (!group || member.card === null) continue;
    const details = element("details");
    const label = element("label", "Character Card");
    const editor = element("textarea");
    editor.rows = 8;
    editor.required = true;
    editor.value = member.card;
    label.append(editor);
    const form = element("form");
    const save = element("button", "Lưu Character Card", "outline");
    save.type = "submit";
    form.append(label, save);
    details.append(element("summary", member.name), form);
    form.onsubmit = event => {
      event.preventDefault();
      void withBusy(async () => {
        if (session?.mode !== "group" || session.id !== group.id) return;
        const current = session.participants.find(item => item.character_id === member.character_id);
        if (!current || current.card === null) return;
        const card = editedField(editor, current.card);
        if (card !== current.card) {
          const path = `${sessionPath()}/characters/${encodeURIComponent(member.character_id)}/card`;
          const saved = await api<{ card: string }>(path, "PUT", { card });
          current.card = saved.card;
          if (livePreview) resetDecisionResult();
        }
        showStatus(status, `Đã lưu Character Card của ${member.name}.`);
      });
    };
    cards.append(details);
  }
}

function clearInspector() {
  get<HTMLDetailsElement>("request-panel").open = false;
  requestJson.hidden = true;
  requestLayers.replaceChildren();
  requestBody.textContent = "";
  get("generation-output").hidden = true;
  get("generation-output-body").textContent = "";
  requestMeta.textContent = "Chưa có lượt inference.";
}

function isolatedLayers(context: IsolatedContext): [string, string][] {
  const { selected_npc_id, sources, public_roster, protocol, history, current_round, current_user_input } = context;
  const selected = public_roster.find(member => member.character_id === selected_npc_id);
  const json = (value: unknown) => JSON.stringify(value, null, 2);
  return [
    ["NPC được chọn", `${selected?.name ?? selected_npc_id} (${selected_npc_id})`],
    ["Character Card riêng", sources.character_card],
    ["Danh tính công khai", json(public_roster)],
    ["Group System Prompt", sources.system_prompt],
    ["Character Context Protocol", protocol],
    ["User Persona", sources.user_persona],
    ["World Context", sources.world_context],
    ["Scenario", sources.scenario],
    ["Event History đã lọc", json(history)],
    ["Projection Round hiện tại", current_round ? json(current_round) : "Round này không có Event được quan sát."],
    ["Current User Input", current_user_input ?? "NPC không quan sát được Player Event của Round này."],
  ];
}

function inspectGroupRequest(
  payload: object, budget: Budget, context: GroupContextSnapshot | IsolatedContext,
  summary?: GenerationSummary, generatedEvent?: GroupEvent,
) {
  if (!("selected_npc_id" in context)) {
    inspectGroup(payload, budget, context, summary);
    return;
  }
  const layers = isolatedLayers(context);
  if (generatedEvent) layers.push(["Event và người quan sát", JSON.stringify(generatedEvent, null, 2)]);
  const metrics = summary ? [
    `Lần gọi API: ${summary.api_calls}`, `Micro-turn: ${summary.micro_turn_count}`,
    `Model yêu cầu: ${summary.requested_model}`,
  ] : [];
  renderInspector(payload, budget, layers.map(([name, content]) => ({ name, messages: [{ role: "", content }] })),
    summary && { ...summary, model: summary.returned_model ?? null }, ["Sequential cách ly · Debug", ...metrics]);
}

function renderContextPreview(result: CharacterContextPreview) {
  const { context, messages, budget } = result;
  const format = new Intl.NumberFormat("vi-VN");
  const factor = new Intl.NumberFormat("vi-VN", { maximumSignificantDigits: 17 });
  const [[, selected], ...layers] = isolatedLayers(context);
  layers.push(["Messages hoàn chỉnh", JSON.stringify(messages, null, 2)]);
  const configured = budget.window !== null && budget.reserved !== null;
  const allowance = configured
    ? ` · Dự phòng ${format.format(budget.reserved!)} token · Context window ${format.format(budget.window!)} token`
    : " · Chưa có cấu hình giới hạn hoặc dự phòng.";
  contextPreviewResult.replaceChildren(
    element("p", `NPC được chọn · ${selected}`, "muted"),
    element("p", `Ước lượng input ${format.format(budget.estimated_input)} token · ${factor.format(budget.bytes_per_token)} byte/token${allowance}`, "muted"),
    ...layers.map(([label, text]) => {
      const detail = element("details", "", "context-layer");
      const content = element("pre", text || "Trống.");
      content.tabIndex = 0;
      detail.append(element("summary", label), content);
      return detail;
    }),
  );
}

function displaySession(next: Session | null, authoritative = false) {
  clearDecisionInspector();
  syncSchedulerControls(null);
  session = next;
  authoritativeHistory = next?.mode === "group" && authoritative;
  contextPreviewResult.replaceChildren();
  contextPreviewNpc.replaceChildren();
  contextPreviewRound.replaceChildren();
  localStorage.setItem("magical-engine.session", next?.id ?? "");
  const group = next?.mode === "group" ? next : null;
  const solo = next?.mode === "group" ? null : next;
  contextForm.hidden = !next;
  closeSession.hidden = !next;
  get("context-empty").hidden = !!next;
  get("solo-card").hidden = !!group;
  get("system-prompt-label").textContent = group ? "Group System Prompt" : "System Prompt";
  get("reset-system-prompt").textContent = group ? "Khôi phục Group System Prompt" : "Khôi phục prompt mặc định";
  get("solo-prompt-notice").hidden = !group?.uses_solo_prompt;
  systemPrompt.value = next?.context.system_prompt ?? "";
  characterCard.value = solo?.context.character_card ?? "";
  userPersona.value = next?.context.user_persona ?? "";
  worldContext.value = next?.context.world_context ?? "";
  scenario.value = next?.context.scenario ?? "";
  clearInspector();
  const last = solo?.turns.at(-1);
  if (last) inspect(last.request, last.budget, last, last);
  message.value = "";
  renderParticipants(group);
  renderHistory();
  renderSessions();
  syncControls();
  showStatus(status, next && !config.settings ? "Hãy lưu cấu hình inference trước khi gửi." : "");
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
  await withBusy(async () => {
    clearDecisionInspector();
    displaySession(await api<Session>(`/api/sessions/${id}`));
  });
}

function editedField(field: HTMLTextAreaElement, original: string) {
  // Textareas normalize line endings. Keep the original value for unedited sources.
  return field.value === original.replace(/\r\n?/g, "\n") ? original : field.value;
}

function contextFields(previous: SharedContext): SharedContext {
  return {
    system_prompt: editedField(systemPrompt, previous.system_prompt),
    user_persona: editedField(userPersona, previous.user_persona),
    world_context: editedField(worldContext, previous.world_context),
    scenario: editedField(scenario, previous.scenario),
  };
}

async function saveContextIfChanged() {
  if (!session) return;
  const previous = session.context;
  const shared = contextFields(previous);
  if (session.mode === "group") {
    const changes = Object.fromEntries((Object.keys(shared) as (keyof SharedContext)[])
      .filter(key => shared[key] !== previous[key]).map(key => [key, shared[key]]));
    if (Object.keys(changes).length) {
      session = await api<GroupSession>(historyPath(sessionPath() + "/context"), "PUT", changes);
      if (livePreview) resetDecisionResult();
    }
    get("solo-prompt-notice").hidden = session.mode !== "group" || !session.uses_solo_prompt;
    return;
  }
  const edits = { ...shared, character_card: editedField(characterCard, session.context.character_card) };
  if (Object.entries(edits).some(([key, value]) => value !== previous[key as keyof SharedContext])) {
    session = await api<Session>(sessionPath() + "/context", "PUT", edits);
  }
}

async function streamTurn<T>(body: object, onEvent: (event: T) => void, path = sessionPath() + "/turns") {
  const response = await request(path, "POST", body);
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
        if (line.trim()) onEvent(JSON.parse(line) as T);
      }
    }
    if (buffer.trim()) onEvent(JSON.parse(buffer) as T);
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

async function runTurn(isRegenerate: boolean) {
  await withBusy(async () => {
    if (!session) return;
    if (session.mode === "group") {
      if (isRegenerate) return;
      if (session.generation_mode === "batch") {
        await runGroupTurn();
      } else if (!openGroupRound()) {
        const text = message.value;
        const body = session.context_mode === "isolated" ? { text, observer_ids: observerIds(playerObservers) } : { text };
        await saveContextIfChanged();
        displaySession(await api<GroupSession>(historyPath(sessionPath() + "/rounds"), "POST", body),
          authoritativeHistory);
        showStatus(status, "Đã mở Round.");
        roundSpeaker.focus();
      }
      return;
    }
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
      await streamTurn<TurnEvent>(isRegenerate ? { regenerate_id: last?.id } : { text }, event => {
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

async function runGroupTurn(round?: GroupRound, speakerId?: string) {
  const text = message.value;
  await saveContextIfChanged();
  if (session?.mode !== "group") return;
  const group = session;
  const isolated = !!round && group.context_mode === "isolated";
  let dispatched: GroupRequest | undefined;
  let committed = false;
  const path = round ? historyPath(`${sessionPath()}/rounds/${round.id}/generations`, isolated && authoritativeHistory)
    : sessionPath() + "/turns";
  const body = round ? { speaker_id: speakerId, ...(isolated && { observer_ids: observerIds(npcObservers) }) } : { text };
  contextPreviewResult.replaceChildren();
  showStatus(status, round ? "Đang chuẩn bị lượt NPC…" : "Đang chuẩn bị batch…");
  await streamTurn<GroupEventStream>(body, event => {
    if (event.type === "request") {
      if ("payload" in event) {
        dispatched = event;
        inspectGroupRequest(event.payload, event.budget, event.context);
      } else {
        clearInspector();
      }
    } else if (event.type === "progress") {
      const current = round && group.rounds.find(item => item.id === round.id);
      if (current && event.round_api_calls !== undefined) {
        current.api_calls = event.round_api_calls;
        renderHistory();
        syncControls();
      }
      showStatus(status, `Đang sinh ${round ? "lượt NPC" : "batch"}… · ${event.api_calls} lần gọi API`);
    } else if (event.type === "error") {
      const label = event.stage === "validation" ? (round ? "Phản hồi không hợp lệ. " : "Batch không hợp lệ. ") : "";
      throw new Error(`${label}${event.message} · ${event.api_calls} lần gọi API`);
    } else {
      committed = true;
      const index = group.rounds.findIndex(item => item.id === event.round.id);
      if (index === -1) group.rounds.push(event.round);
      else group.rounds[index] = event.round;
      if (event.visibility_restricted !== undefined) group.visibility_restricted = event.visibility_restricted;
      if (!round) message.value = "";
      renderHistory();
      if (dispatched && event.generation) {
        const generated = isolated ? event.round.events.find(item => item.generation_id === event.generation?.id)
          : undefined;
        inspectGroupRequest(dispatched.payload, dispatched.budget, dispatched.context, event.generation, generated);
        if (generated) {
          get("generation-output-body").textContent = generated.content;
          get("generation-output").hidden = false;
        }
      }
      const saved = round ? "Đã lưu micro-turn." : "Đã lưu Round.";
      showStatus(status, event.generation
        ? `${saved} · ${event.generation.api_calls} lần gọi API · ${event.generation.micro_turn_count} micro-turn`
        : "Đã lưu phản hồi. Nội dung chỉ hiển thị cho người quan sát.");
      history.lastElementChild?.scrollIntoView({ block: "nearest" });
    }
  }, path);
  if (!committed) throw new Error("Luồng phản hồi đã ngắt. Mở lại phiên để kiểm tra Round trước khi gửi lại.");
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
get<HTMLInputElement>("authoritative-history").onchange = event => {
  const authoritative = (event.currentTarget as HTMLInputElement).checked;
  if (!authoritative) {
    clearDecisionInspector();
    syncSchedulerControls(null);
  }
  void withBusy(async () => {
    if (session?.mode !== "group") return;
    if (!authoritative) {
      authoritativeHistory = false;
      session = { ...session, rounds: [] };
      syncContextPreview(session);
      syncDecisionControls(null);
      clearInspector();
      renderHistory();
    }
    session = await api<GroupSession>(historyPath(sessionPath(), authoritative));
    authoritativeHistory = authoritative;
    clearInspector();
    renderHistory();
  });
};
contextPreviewNpc.onchange = contextPreviewRound.onchange = () => {
  contextPreviewResult.replaceChildren();
  syncControls();
};
contextPreviewForm.onsubmit = event => {
  event.preventDefault();
  const speakerId = contextPreviewNpc.value;
  const roundId = contextPreviewRound.value;
  if (session?.mode !== "group" || !authoritativeHistory || !speakerId || !roundId) return;
  void withBusy(async () => {
    contextPreviewResult.replaceChildren();
    const query = new URLSearchParams({ speaker_id: speakerId, view: "authoritative" });
    const result = await api<CharacterContextPreview>(`${sessionPath()}/rounds/${encodeURIComponent(roundId)}/context-preview?${query}`);
    renderContextPreview(result);
  });
};
decisionForm.oninput = event => {
  if (event.target !== decisionNpc && event.target !== decisionRound && event.target !== get("decision-fixture")) {
    decisionQuestionId = "";
  }
};
decisionNpc.onchange = decisionRound.onchange = () => {
  resetDecisionResult();
  syncControls();
};
decisionKind.onchange = () => {
  decisionQuestionId = "";
  resetDecisionResult();
  syncControls();
};
decisionForm.onsubmit = event => {
  event.preventDefault();
  void inspectDecision("evaluate");
};
get<HTMLButtonElement>("decision-preview").onclick = () => void inspectDecision("preview");
get<HTMLButtonElement>("decision-list").onclick = () => void inspectDecision("list");
get<HTMLButtonElement>("decision-read").onclick = () => void inspectDecision("read");
npcSelect.onchange = renderNpcSummary;
sessionMode.onchange = renderSessionMode;
closeSession.onclick = () => displaySession(null);
generationMode.onchange = () => {
  const selected = generationMode.value;
  const context_mode = selected === "isolated" ? "isolated" : "full";
  const mode = selected === "isolated" ? "sequential" : selected;
  void withBusy(async () => {
    if (session?.mode !== "group") return;
    await saveContextIfChanged();
    session = await api<GroupSession>(historyPath(sessionPath() + "/generation-mode"), "PUT", { mode, context_mode });
    const label = context_mode === "isolated" ? "Sequential cách ly" : mode === "sequential" ? "Sequential" : "Batch";
    showStatus(status, `Đã chọn ${label}.`);
  });
};
roundSpeaker.onchange = syncControls;
generateSequential.onclick = () => {
  const round = openGroupRound();
  const speakerId = roundSpeaker.value;
  if (round && speakerId) void withBusy(() => runGroupTurn(round, speakerId));
};
closeRound.onclick = () => {
  const round = openGroupRound();
  if (!round) return;
  void withBusy(async () => {
    session = await api<GroupSession>(historyPath(`${sessionPath()}/rounds/${round.id}/close`), "POST");
    renderHistory();
    showStatus(status, "Đã kết thúc Round.");
  });
};
sessionForm.onsubmit = event => {
  event.preventDefault();
  void withBusy(async () => {
    clearDecisionInspector();
    const world_id = worldSelect.value;
    const npc_ids = Array.from(groupNpcOptions.querySelectorAll<HTMLInputElement>("input:checked"), input => input.value);
    const group = sessionMode.value === "group";
    if (group && npc_ids.length < 2) throw new Error("Chọn ít nhất hai NPC cho phiên nhóm.");
    const created = await api<Session>("/api/sessions", "POST", group
      ? { world_id, mode: "group", npc_ids }
      : { world_id, npc_id: npcSelect.value });
    sessions.unshift(created.mode === "group" ? {
      id: created.id, world_id: created.world_id, created_at: created.created_at,
      mode: created.mode, npc_count: created.participants.length - 1,
    } : created);
    displaySession(created);
  });
};
contextForm.onsubmit = event => {
  event.preventDefault();
  void withBusy(async () => {
    await saveContextIfChanged();
    renderHistory();
    showStatus(status, session?.mode === "group" ? "Đã lưu dữ liệu chung của phiên nhóm."
      : "Đã lưu dữ liệu cho lượt mới trong phiên.");
  });
};
get<HTMLButtonElement>("reset-system-prompt").onclick = () => {
  void withBusy(async () => {
    const query = session?.mode === "group" ? "?mode=group" : "";
    const defaults = await api<{ system_prompt: string }>(`/api/context-defaults${query}`);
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
    if (name === "openrouter_output_field") continue;
    const field = configField(name);
    if (field instanceof HTMLInputElement && field.type === "checkbox") field.checked = !!value;
    else field.value = value == null ? "" : String(value);
  }
  if (config.settings?.provider === "openrouter") {
    configField("output_field").value = String(config.settings.openrouter_output_field ?? "max_completion_tokens");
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
      max_batch_micro_turns: numeric("max_batch_micro_turns"),
      bytes_per_token: bytesPerToken,
      temperature: numeric("temperature"),
      top_p: numeric("top_p"),
      timeout_seconds: numeric("timeout_seconds"),
      output_field: openRouter ? (config.settings?.output_field ?? "max_tokens") : configField("output_field").value,
      openrouter_output_field: openRouter ? configField("output_field").value : (config.settings?.openrouter_output_field ?? "max_completion_tokens"),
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
    renderSessionMode();
    renderSessions();
    const remembered = localStorage.getItem("magical-engine.session");
    const chosen = remembered === "" ? undefined : sessions.find(item => item.id === remembered) ?? sessions[0];
    if (chosen) displaySession(await api<Session>(`/api/sessions/${chosen.id}`));
    await renderBaselines();
  });
}

void initialize();

void initializeQA();
