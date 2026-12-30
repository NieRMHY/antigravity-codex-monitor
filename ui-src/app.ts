import {
  App,
  applyDocumentTheme,
} from '@modelcontextprotocol/ext-apps';
import { panelIcon, wireDefaultPages, checkpointList } from './panel-views';
import { showAccess } from './session-access';
import { bindApprovals } from './approvals';
import { bindChildren } from './children';
import { openInspection, renderInspection, type Inspection } from './inspection';
import { bindPicker, positionPicker, togglePicker, syncSelects } from './picker';
import { wireDeckSize } from './deck-size';
import { wireTaskTools, goalTools, goalPhaseLabel, type DshOptions, type Goal } from './task-tools';
import { bindShell, language, tr, type Language } from './language';
import { wireConversationMenu, type DeleteReply, type StopTarget } from './conversation-menu';
import { wireUpdates, type UpdateAction, type UpdateState } from './updates';
import { wireQuota, type CodexQuota } from './quota';
import { diffRows, highlightCode, highlightCommand, renderCommandOutput } from './highlighting';

type Executor = 'codex' | 'dsh';
type CodexTransport = 'app-server' | 'exec';
type CodexSpeed = 'inherit' | 'standard' | 'fast';
type WorkspaceMode = 'auto' | 'in-place' | 'worktree';
type Availability = Record<Executor, { available: boolean; label?: string; reason?: string; version?: string }>;
type FileSummary = { path: string; kind: string; move_path?: string };
type DiffChange = FileSummary & { diff: string };
type TurnEvent =
  | { kind: 'commentary'; ts: string; text: string }
  | { kind: 'command'; call_id?: string; tool?: string; is_shell?: boolean; phase?: 'waiting' | 'returned' | 'error' | 'interrupted'; started_ms?: number; ts: string; cmd: string; exit_code: number | null; duration_s: number | null; output: string }
  | { kind: 'file_change'; ts: string; changes: DiffChange[] };
type TokenStats = { input?: number; cached?: number; output?: number; reasoning?: number; total: number; scope?: 'request' | 'session' | 'turn' };
type TextField = 'prompt' | 'final_message';
type FollowupMode = 'event' | 'timer';

type QuestionAddress = {conversation_id: string; dispatch_id: string; question_id: string};
type QuestionNotice = QuestionAddress & {deck_page?: number; session_id: string; executor: Executor; task_title: string; source?: string; header?: string; question?: string};
type SubmittedAnswer = {question: string; values: string[]};
type QuestionReceipt = QuestionAddress & {reply_id: string; delivery_state: string; attempt_id: string;
  origin?: 'agent' | 'panel' | 'delegate'; answer_items?: SubmittedAnswer[]; answer_items_truncated?: boolean;
  child_dispatch_id?: string; error_message?: string; updated_ms?: number};
type QuestionItem = {id?: string; header?: string; title?: string; question?: string; approval_label_lines?: number[]; multi_select?: boolean;
  multiSelect?: boolean; options?: {label: string; description?: string}[]};
type PendingQuestion = {answer_until?: number; native?:{policy:string; sandbox:string; expires:number; delegated_until?:number}; detail_revision?: string; question_id: string; attempt_id: string; revision: number; kind: string; source: string;
  reply_route: string; notification_state: string; questions: QuestionItem[]; latest_reply?: QuestionReceipt};
type DshEntry = {seq:number; prompt?:string; reply?:string; status:string; source?:string; time?:number;
  host?:string; scheduled?:boolean; plan_count?:number; truncated?:boolean; has_earlier?:boolean};
type NativePage = {entry:DshEntry; text:string; start:number; length:number; next:number|null;
  previous_seq:number|null; next_seq:number|null};
type PanelSteer = {steer_id: string; delivery_state?: string; child_dispatch_id?: string};
type Turn = {
  panel_steer?: PanelSteer;
  pending_questions?: PendingQuestion[];
  question_replies?: QuestionReceipt[];
  omitted_question_replies?: number;
  latest_question_reply?: QuestionReceipt;
  direction?: string;
  workspace_kind?: string;
  workspace?: {requested?:string; policy:string; actual:string; directory:string; source:string; snapshot:string;
      revision?:string; shared_with:string[]; related:{dispatch_id:string;executor:string;directory:string;conversation_id?:string}[];
      waiting_for:string[]; ready:boolean; active?:{dispatch_id:string;executor:string;directory:string;shared:boolean;conversation_id?:string}[]};
  dispatch_notices?:{sender:string;target:string;state:string;created_ms:number;reason?:string}[];
  stop_state?:string;
  waiting_for_idle?:{reason:string;since:number;limit_ms:number};
  terminal_delivery?:{state:string;batch?:string;reason?:string}|null;
  cancel_token?: string;
  worker_running?: boolean;
  omitted_events?: number;
  omitted_files?: number;
  round_number?: number | null;
  conversation_id?: string;
  turn_id: string;
  executor?: Executor;
  last_event_ms?: number | null;
  codex_speed?: CodexSpeed;
  service_tier?: string;
  dispatch_id?: string;
  followup_mode?: FollowupMode;
  parent_dispatch_id?: string | null;
  origin?: 'agent' | 'panel';
  can_continue?: boolean;
  session_owner?: string;
  initiated_by?: string;
  child_count?: number;
  child_attempt?: string;
  owner_revision?: number;
  latest_parent?: string;
  continue_revision?: string;
  started_ms: number | null;
  started_fmt: string;
  ended_fmt: string;
  duration_s: number | null;
  status: string;
  model: string;
  model_display?: string;
  model_inherited?: boolean;
  launch_codex_model?: string;
  requested_codex_model?: string;
  codex_model_source?: "request" | "panel" | "env" | "cli";
  dispatcher_model?: string;
  dispatcher_effort?: string;
  effort: string;
  cwd: string;
  prompt: string;
  final_message: string;
  prompt_revision?: string;
  final_message_revision?: string;
  events: TurnEvent[];
  files: FileSummary[];
  cmd_count: number;
  tokens: TokenStats | null;
  native_session_id?: string;
  goal?: Goal;
  goal_attempt?: string;
  compact_action?: {state: 'idle' | 'queued' | 'running' | 'completed' | 'failed'; turn_id: string; error?: string};
  dsh_context?: {used?:number; window?:number; updated_ms?:number; compactions?:number; compacting?:boolean; estimated?:boolean};
  omitted_dsh_external?:number;
  dsh_external?: DshEntry[];
  activity_preview?: (TurnEvent & {count?:number}) | {kind:'external';status:string;text:string;scheduled:boolean};
  launch_state?: string;
  dsh_external_running?: boolean;
  dsh_schedule_token?: string;
  dsh_history?:string;
  dsh_earlier?:boolean;
  dsh_sync_issue?:string;
  dsh_synced_ms?:number;
  dsh_scheduled?:boolean;
  receipt_policy?:'normal'|'silent';
  continue_receipt_policy?:'normal'|'silent';
  dsh_external_started_ms?:number;
  dispatch_created_ms?:number;
  dsh_permission?:string;
  dsh_approval_policy?:string;
  dsh_agent?:string;
  dsh_delivery?:string;
  dsh_observed?:DshEntry;
  transport_kind?:string;
  codex_context?: {used?: number; window?: number; updated_ms?: number; compacting?: boolean; compactions?: number};
};
type RowKey = [string, string, string];
type Session = {
  first_prompt?: string;
  first_started_ms?: number;
  task_created_ms?: number;
  turn_count?: number;
  history_preview?: boolean;
  display_owner?: string;
  dsh_workspace?: {id:string;title?:string};
  session_id: string;
  executor?: Executor;
  conversation_id?: string;
  dispatch_ids?: string[];
  direction?: 'ag_to_codex' | 'ag_to_dsh' | 'local_codex';
  cwd: string;
  project: string;
  display_title?: string;
  project_key?: string;
  project_root?: string;
  model: string;
  dispatcher_model?: string;
  effort: string;
  updated_fmt: string;
  updated_ms: number | null;
  tokens_used: number;
  status: string;
  followup_mode?: FollowupMode;
  turns: Turn[];
};
type DashboardState = {
  supports_overview_owner?: boolean;
  runtime?: Pick<UpdateState, 'installed_version' | 'reload_required' | 'runtime_error' | 'runtime_file' | 'tool_loading'>;
  supports_history_previews?: boolean;
  supports_session_detail?: boolean;
  detail_only?: boolean;
  history_projects?: Record<string,{id:string;name:string}>;
  new_chat_defaults?: boolean;
  language?: Language;
  pending_questions?: QuestionNotice[];
  history_version?: number;
  history_query?: string;
  history_page?: number;
  supports_task_paging?: boolean;
  history_total?: number;
  deck_keys?: RowKey[];
  deck_total?: number;
  deck_page?: number;
  deck_more?: boolean;
  deck_status_counts?: Record<string,number>;
  deck_conversation?: string;
  selected_page?: number;
  selected_history_page?: number;
  selected_key?: RowKey;
  detail_deferred?: boolean;
  list_revision?: string;
  list_updated?: boolean;
  running_target?: {key:RowKey; page:number; count:number};
  history_more?: boolean;
  history_session_ids?: string[];
  history_keys?: [string, string, string][];
  chat_titles?: Record<string,string>;
  chat_tokens?: Record<string,string>;
  write_sandbox?: string;
  configured_fast?: boolean | null;
  dsh_inspection?: Inspection;
  conversation_id?: string;
  route_executor?: Executor | null;
  followup_mode?: FollowupMode;
  catalog_cwd?: string;
  next_codex_speed?: CodexSpeed;
  codex_model_policy?: 'inherit_only' | 'allow_override';
  dsh_model_policy?: 'inherit_only' | 'allow_override';
  default_dsh_model?: string | null;
  next_dsh_effort?: string | null;
  dsh_allow_subagents?: boolean;
  model_policy_managed?: boolean;
  next_codex_effort?: string | null;
  default_codex_model?: string | null;
  default_executor?: 'ask' | Executor;
  workspace_mode?: WorkspaceMode;
  workspace_location?: {enabled:boolean;parallel_writes?:boolean;root:string;candidates:{dispatch_id:string;directory:string;target:string;retry?:boolean}[]};
  default_workspace_mode?: WorkspaceMode;
  dsh_defaults?: DshOptions;
  dsh_options?: DshOptions;
  global_defaults?: {
    dispatch_policy?: DispatchPolicy | 'unavailable';
    has_personal_rule?: boolean;
    codex_transport?: CodexTransport;
    codex_auto_read?: boolean;
    dsh_receipt?: 'normal' | 'silent';
    receipt_revision?: number;
    default_executor: 'ask' | Executor;
    workspace_mode: WorkspaceMode;
    codex: { policy: 'inherit_only' | 'allow_override'; model: string | null; effort: string | null; speed: CodexSpeed };
    dsh: { policy: 'inherit_only' | 'allow_override'; model: string | null; effort: string | null; allow_subagents: boolean };
  };
  pending_choice?: { dispatch_id: string; prompt: string; requested_workspace_mode?: WorkspaceMode; workspace_confirmation?: boolean; receipt_policy?: 'normal' | 'silent'; followup_mode?: FollowupMode; cwd?: string; mode?: string; effort?: string; requested_codex_model?: string | null; codex_speed?: CodexSpeed | null } | null;
  executors?: Availability;
  generated_at?: string;
  server_time_ms?: number;
  codex_quota?: CodexQuota | null;
  fingerprint?: string;
  focus_session_id?: string;
  focus_dispatch_id?: string;
  opened_at_ms?: number;
  changed?: boolean;
  sessions?: Session[];
};
export type { DashboardState, Turn, Session, Executor, CodexSpeed };

const isWebMode = window.parent === window;
let demoMode = false;

const newApp = () => new App({ name: 'Codex Monitor', version: '2.8.15' }, {});
let app = isWebMode ? null : newApp();
let releasePanel: ReturnType<typeof wireUpdates> | undefined;

async function updateRequest(action: UpdateAction, args: Record<string, string>): Promise<UpdateState> {
  let result: UpdateState | undefined;
  if (isWebMode) {
    const read = action === 'check';
    const params = new URLSearchParams();
    if (args.manual) params.set('manual', '1');
    if (args.target) params.set('target', args.target);
    const query = params.toString();
    const response = await fetch(read ? '/api/update' + (query ? '?' + query : '') : '/api/update/' + action, read ? {cache: 'no-store'} : {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-Monitor-Action': 'update'},
      body: JSON.stringify(args),
    });
    result = await response.json();
    if (!response.ok && !result?.error) throw Error(tr("Monitor 更新服务暂时不可用"));
  } else if (app && connected) {
    const names = {check:'check_monitor_update', install:'install_monitor_update', dismiss:'dismiss_monitor_upgrade', cli:'manage_codex_cli_update'};
    const response = await app.callServerTool({name:names[action], arguments:action === 'check' && args.manual ? {...args, manual:true} : args}, {timeout: 180000});
    result = response.structuredContent as UpdateState | undefined;
    if (response.isError && !result?.error) throw Error(tr("Monitor 更新服务暂时不可用"));
  }
  if (result?.error) throw Error(result.error);
  if (!result?.installed_version && !result?.runtime_error) throw Error(tr("请重新加载 Monitor MCP 后再试"));
  return result;
}
let connected = false;
let connecting = false;
let retryAfter = 0;
let retryDelay = 500;
let allHistory = isWebMode;
let syncHistoryScopes = () => {};
let refreshExecutors = false;
let searchTimer = 0;
type EventPage = { start: number; end: number; events: TurnEvent[] };
const earlierEvents = new Map<string, EventPage>();
type ReplyDraft = { text: string; dispatchId: string; error: string; sending: boolean };
const replyDrafts = new Map<string, ReplyDraft>();
type Answer = {selected: string[]; text: string};
type QuestionDraft = {address: QuestionAddress; question?: PendingQuestion; answers: Answer[]; replyId: string;
  sending: boolean; error: string; receipt?: QuestionReceipt};
const questionDrafts = new Map<string, QuestionDraft>();
let choiceSpeedDraft: {dispatchId: string; fast: boolean} | undefined;
let pendingReceipt: {owner:string; id:string; value:string} | undefined;
const editorPositions = new Map<string, {editor: string; start: number; end: number; direction: HTMLTextAreaElement['selectionDirection']}>();

let state: DashboardState =
  (window as unknown as { __INITIAL_STATE__?: DashboardState }).__INITIAL_STATE__ || { sessions: [] };
let refreshConversationMenu: (() => void) | undefined;
let autoFollow = true;
let inspectedSession: string | null = null;
let searchQuery = '';
let lastFingerprint = '';
let stateEpoch = 0;
let pollInFlight: number | null = null;
let pinnedTarget: { sessionId?: string; dispatchId?: string } | null = null;
let pinResolved = false;
let runningAtPinRelease: Set<string> | null = null;
let expandedKeys = new Set<string>();
let userToggledTraces = new Map<string, boolean>();
let compactListHtml: string | null = null;
let wideListHtml: string | null = null;
let userToggledGroups = new Map<string, boolean>();
let settingRequest = 0;
let choiceBusy = false;
let switchingRoute: {conversation: string; executor: Executor} | undefined;
let modelError = '';
const stopFeedback = new Map<string, {pending: boolean; message: string}>();
let choiceError = '';
let hostConversation = '';
let upgradeConversation = '';
let upgradeMethods = new Map<string, FollowupMode>();
let hostCatalogCwd = '';
let viewedConversation: string | null = null;
// A temporary history filter must not turn the global pane into a bound chat.
let historyConversation = '';
// Browsing another deck never changes the identity used by settings or actions.
let browseOwner = '';
let homeSelection: {key:string | null; sid:string | null} | null = null;
let historyPage = 0;
let deckPage = 0;
let listRevision = '';
let pageFailed = false;
const sharedPages = () => !allHistory && !searchQuery.trim();

let detailEpoch = 0;
function displayOwner(s: Session): string {
  return s.display_owner ?? s.turns.at(-1)?.session_owner ?? s.conversation_id ?? '';
}
function panelConversation(): string {
  return hostConversation || historyConversation || viewedConversation || '';
}
function webHistoryScope(): Record<string,string> {
  return allHistory ? {scope:'all'} : {scope:'current',conversation_id:panelConversation() || state.conversation_id || ''};
}
function currentScopeOwner(): string {
  if (hostConversation) return hostConversation;
  // Overview may auto-select a task. A standalone task never inherits the last chat.
  const selected = state.sessions?.find(s => rowKey(s) === selectedKey);
  return (state.pending_choice ? state.conversation_id :
    selected ? selected.conversation_id : (viewedConversation ?? state.conversation_id)) || '';
}

function setHistoryScope(all: boolean, afterSync?: () => void): void {
  if (choiceBusy) { syncHistoryScopes(); return; }
  const target = all ? '' : currentScopeOwner();
  if (!all && !target) {
    syncHistoryScopes();
    releasePanel?.showHint(tr("请先选择属于反重力对话的任务。"));
    return;
  }
  historyConversation = hostConversation ? '' : target;
  if (!all && browseOwner) {
    browseOwner = '';
    deckPage = 0;
    selectedKey = inspectedSession = homeSelection?.key || null;
    selectedSid = homeSelection?.sid || null;
    homeSelection = null;
    deckExpanded = false;
  }
  allHistory = all;
  listRevision = '';
  historyPage = all ? 0 : deckPage;
  if (!all && searchQuery) historyPage = 0;
  syncHistoryScopes();
  stateEpoch++; lastFingerprint = ''; pinnedTarget = null;
  void pollNow(afterSync);
}

function switchToInspection(target: string): void {
  if (!target || !allHistory || currentScopeOwner() !== target || !app || demoMode || isWebMode) return;
  setHistoryScope(false, () => {
    if (!allHistory && panelConversation() === target && state.conversation_id === target) openInspection();
  });
}

let deferredDispatch = '';
const confirmingDispatches = new Map<string, Executor>();
const dispatchedChoices = new Set<string>();
const choiceChecks = new Map<string, {conversation: string; focusOnStart: boolean; error?: string}>();
const commandExpansion = new Map<string, boolean>();
let lastRunningJumpKey = '';
let followedStart = -1;
let observedRounds = new Set<string>();
let userPinnedTheme: string | null = null;

const MOON_SVG = '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16.2 12.1A6.5 6.5 0 0 1 7.9 3.8a6.5 6.5 0 1 0 8.3 8.3z"/></svg>';
const SUN_SVG = '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="10" cy="10" r="3.4"/><path d="M10 2.5v1.8M10 15.7v1.8M2.5 10h1.8M15.7 10h1.8M4.7 4.7l1.3 1.3M14 14l1.3 1.3M15.3 4.7L14 6M6 14l-1.3 1.3"/></svg>';

const GEMINI_SVG = `<svg class="avatar-svg" viewBox="0 0 24 24" aria-hidden="true">
  <g clip-path="url(#gemStarClip)">
    <rect width="24" height="24" fill="#4285F4"/>
    <circle cx="4" cy="4" r="14" fill="url(#gemRed)"/>
    <circle cx="4" cy="20" r="14" fill="url(#gemYellow)"/>
    <circle cx="20" cy="20" r="13.5" fill="url(#gemGreen)"/>
    <circle cx="20" cy="4" r="14" fill="url(#gemBlue)"/>
  </g>
</svg>`;

const OPENAI_SVG = `<svg class="avatar-svg" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M22.282 9.821a5.985 5.985 0 0 0-.516-4.91 6.046 6.046 0 0 0-6.51-2.9A6.065 6.065 0 0 0 4.981 4.18a5.985 5.985 0 0 0-3.998 2.9 6.046 6.046 0 0 0 .743 7.097 5.98 5.98 0 0 0 .51 4.911 6.051 6.051 0 0 0 6.515 2.9A5.985 5.985 0 0 0 13.26 24a6.056 6.056 0 0 0 5.772-4.206 5.99 5.99 0 0 0 3.997-2.9 6.056 6.056 0 0 0-.747-7.073zM13.26 22.43a4.476 4.476 0 0 1-2.876-1.04l.141-.081 4.779-2.758a.795.795 0 0 0 .392-.681v-6.737l2.02 1.168a.071.071 0 0 1 .038.052v5.583a4.504 4.504 0 0 1-4.494 4.494zM3.6 18.304a4.47 4.47 0 0 1-.535-3.014l.142.085 4.783 2.759a.771.771 0 0 0 .78 0l5.843-3.369v2.332a.08.08 0 0 1-.033.062L9.74 19.95a4.5 4.5 0 0 1-6.14-1.646zM2.34 7.896a4.485 4.485 0 0 1 2.366-1.973V11.6a.766.766 0 0 0 .388.676l5.815 3.355-2.02 1.168a.076.076 0 0 1-.071 0l-4.83-2.786A4.504 4.504 0 0 1 2.34 7.872zm16.597 3.855l-5.833-3.387L15.119 7.2a.076.076 0 0 1 .071 0l4.83 2.791a4.494 4.494 0 0 1-.676 8.105v-5.678a.79.79 0 0 0-.407-.667zm2.01-3.023l-.141-.085-4.774-2.782a.776.776 0 0 0-.785 0L9.409 9.23V6.897a.066.066 0 0 1 .028-.061l4.83-2.787a4.5 4.5 0 0 1 6.68 4.66zm-12.64 4.135l-2.02-1.164a.08.08 0 0 1-.038-.057V6.075a4.5 4.5 0 0 1 7.375-3.453l-.142.08L8.704 5.46a.795.795 0 0 0-.393.681zm1.097-2.365l2.602-1.5 2.607 1.5v2.999l-2.597 1.5-2.607-1.5z"/></svg>`;

const MINI_GEMINI_SVG = `<svg class="mini-icon" viewBox="0 0 24 24" aria-hidden="true"><g clip-path="url(#gemStarClip)"><rect width="24" height="24" fill="#4285F4"/><circle cx="4" cy="4" r="14" fill="url(#gemRed)"/><circle cx="4" cy="20" r="14" fill="url(#gemYellow)"/><circle cx="20" cy="20" r="13.5" fill="url(#gemGreen)"/><circle cx="20" cy="4" r="14" fill="url(#gemBlue)"/></g></svg>`;
const MINI_OPENAI_SVG = `<svg class="mini-icon" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M22.282 9.821a5.985 5.985 0 0 0-.516-4.91 6.046 6.046 0 0 0-6.51-2.9A6.065 6.065 0 0 0 4.981 4.18a5.985 5.985 0 0 0-3.998 2.9 6.046 6.046 0 0 0 .743 7.097 5.98 5.98 0 0 0 .51 4.911 6.051 6.051 0 0 0 6.515 2.9A5.985 5.985 0 0 0 13.26 24a6.056 6.056 0 0 0 5.772-4.206 5.99 5.99 0 0 0 3.997-2.9 6.056 6.056 0 0 0-.747-7.073zM13.26 22.43a4.476 4.476 0 0 1-2.876-1.04l.141-.081 4.779-2.758a.795.795 0 0 0 .392-.681v-6.737l2.02 1.168a.071.071 0 0 1 .038.052v5.583a4.504 4.504 0 0 1-4.494 4.494zM3.6 18.304a4.47 4.47 0 0 1-.535-3.014l.142.085 4.783 2.759a.771.771 0 0 0 .78 0l5.843-3.369v2.332a.08.08 0 0 1-.033.062L9.74 19.95a4.5 4.5 0 0 1-6.14-1.646zM2.34 7.896a4.485 4.485 0 0 1 2.366-1.973V11.6a.766.766 0 0 0 .388.676l5.815 3.355-2.02 1.168a.076.076 0 0 1-.071 0l-4.83-2.786A4.504 4.504 0 0 1 2.34 7.872zm16.597 3.855l-5.833-3.387L15.119 7.2a.076.076 0 0 1 .071 0l4.83 2.791a4.494 4.494 0 0 1-.676 8.105v-5.678a.79.79 0 0 0-.407-.667zm2.01-3.023l-.141-.085-4.774-2.782a.776.776 0 0 0-.785 0L9.409 9.23V6.897a.066.066 0 0 1 .028-.061l4.83-2.787a4.5 4.5 0 0 1 6.68 4.66zm-12.64 4.135l-2.02-1.164a.08.08 0 0 1-.038-.057V6.075a4.5 4.5 0 0 1 7.375-3.453l-.142.08L8.704 5.46a.795.795 0 0 0-.393.681zm1.097-2.365l2.602-1.5 2.607 1.5v2.999l-2.597 1.5-2.607-1.5z"/></svg>`;
const DSH_SVG = '<svg class="avatar-svg" viewBox="0 0 24 24" aria-hidden="true"><use href="#dsh-official"/></svg>';
const MINI_DSH_SVG = DSH_SVG.replace('avatar-svg', 'mini-icon mini-dsh');
const MINI_ARROW_SVG = `<svg class="mini-arrow" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 6h7M6.8 3.2L9.5 6 6.8 8.8"/></svg>`;

const PROJECT_ICONS = `<svg class="proj-chevron" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 4l4 4-4 4"/></svg>
  <svg class="proj-folder" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round" aria-hidden="true"><path d="M1.8 4.2a1.2 1.2 0 0 1 1.2-1.2h3.1l1.3 1.4H13a1.2 1.2 0 0 1 1.2 1.2v6.2A1.2 1.2 0 0 1 13 13H3a1.2 1.2 0 0 1-1.2-1.2V4.2z"/></svg>`;

function esc(s: unknown): string {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function executorLabel(executor?: Executor): string {
  return executor === 'dsh' ? 'DSH' : 'Codex';
}

let lastSessionTurnKey = '';
let lastRenderedSid: string | null = null;
let syncFollowup: ReturnType<typeof wireFollowupHint>;
function followupLabel(mode?: FollowupMode): string {
  if (mode === 'event') return tr("事件通知");
  if (mode === 'timer') return tr("定时跟进");
  return '';
}

let lastRoundMarkup: string[] = [];
let feedUpdateDeferred = false;
const taskScrollPositions = new Map<string, number>();
const taskLogDetails = new Map<string, {open: string[]; inner: Map<string, number>}>();
let deckExpanded = false;

function cardId(s: Session): string {
  return s.dispatch_ids?.[0] || s.session_id;
}

function taskExecutor(s: Session): Executor {
  return s.turns.at(-1)?.executor || s.executor || 'codex';
}

function taskOrder(a:Session, b:Session): number {
  const localLive = (s: Session) => !s.conversation_id && s.status === 'running';
  if (localLive(a) !== localLive(b)) return localLive(a) ? -1 : 1;
  const stamp = (s: Session) => {
    if (s.task_created_ms != null) return s.task_created_ms;
    if (s.history_preview && s.first_started_ms != null) return s.first_started_ms;
    // Older hosts sometimes put the owner and dispatch list on the row only.
    const first = s.turns.reduce((time,t) => t.dispatch_id || t.conversation_id || s.conversation_id
      ? Math.min(time, t.dispatch_created_ms ?? t.started_ms ?? Infinity) : time, Infinity);
    if (Number.isFinite(first)) return first;
    if (s.conversation_id) return 0;
    return s.turns.reduce((time,t) => Math.max(time, t.last_event_ms ?? 0,
      (t.started_ms ?? 0) + (t.duration_s ?? 0)*1000), s.updated_ms ?? 0);
  };
  return stamp(b) - stamp(a) || (rowKey(a) < rowKey(b) ? -1 : rowKey(a) === rowKey(b) ? 0 : 1);
}

function orderedRows(sessions: Session[], keys: RowKey[]): Session[] {
  const index = new Map(sessions.map(s => [rowKey(s), s]));
  return keys.map(k => index.get(JSON.stringify(k))).filter((s):s is Session => !!s);
}

function computeMultiTaskCohort(sessions: Session[], conversation = state.conversation_id || '', snapshot = state): Session[] {
  const target = browseOwner || conversation;
  const scoped = sessions.filter(s => displayOwner(s) === target && (s.conversation_id || '') === target);
  return snapshot.deck_keys ? orderedRows(scoped, snapshot.deck_keys) : scoped.sort(taskOrder);
}

function cleanActivityLine(text = ''): string {
  for (const line of text.split(/\r?\n/)) {
    if (/^\s*(?:\x60{3}|~~~|[-*_]{3,}\s*$)/.test(line)) continue;
    const clean = line.replace(/^\s*(?:>\s*|#{1,6}\s+|[-*+]\s+|\d+[.)]\s+)+/, '')
      .replace(/!?\[([^\]]+)\]\([^)]+\)/g, '$1').replace(/(\*\*|__|~~|\x60+)(.*?)\1/g, '$2')
      .replace(/(^|\s)([*_])(.+?)\2(?=\s|$|[.,，。])/g, '$1$3').trim();
    if (clean) return clean;
  }
  return '';
}

type CommandEvent = Extract<TurnEvent, {kind:'command'}>;
function commandFailed(ev: CommandEvent): boolean {
  return ev.phase === 'error' || (ev.exit_code != null && ev.exit_code !== 0);
}

function compactCommandText(raw: string): string {
  const command = raw.trim();
  const unwrap = (text: string) => text.replace(/^(["'])([\s\S]*)\1$/, '$2').trim();
  const executable = /^(?:"([^"]+)"|'([^']+)'|([^\s]+))\s+([\s\S]+)$/.exec(command);
  if (!executable) return unwrap(command);
  const name = (executable[1] || executable[2] || executable[3]).split(/[\\/]/).pop()!.replace(/\.exe$/i, '').toLowerCase();
  const args = executable[4];
  let prefix: RegExp | undefined;
  if (name === 'powershell' || name === 'pwsh') prefix = /^(?:-[A-Za-z][\w-]*(?:\s+(?!-)[^\s]+)?\s+)*?-(?:command|c)\s+/i;
  else if (name === 'cmd') prefix = /^(?:\/[dsq]\s+)*\/c\s+/i;
  else if (['bash', 'sh', 'zsh'].includes(name)) prefix = /^-l?c\s+/;
  const match = prefix?.exec(args);
  if (!match) return unwrap(command);
  return unwrap(args.slice(match[0].length));
}

function commandActivity(ev: CommandEvent): string {
  const cmd = '$ ' + compactCommandText(ev.cmd || '').replace(/\s+/g, ' ').trim();
  if (commandFailed(ev)) return (ev.exit_code == null ? tr("命令失败") : tr("命令退出 ") + ev.exit_code) + tr('：') + cmd;
  if (ev.phase === 'interrupted') return tr("未收到结果：") + cmd;
  return ev.phase === 'waiting' || (!ev.phase && ev.exit_code == null) ? cmd + tr("（等待结果）") : tr("已执行：") + cmd;
}

const fileKinds = new Map([
  ['add', {label:'新建', mark:'+', css:'k-add'}],
  ['delete', {label:'删除', mark:'−', css:'k-del'}],
  ['write', {label:'写入', mark:'写入', css:'k-write'}],
  ['rename', {label:'重命名', mark:'重命名', css:'k-upd'}],
]);
const updatedFile = {label:'修改', mark:'~', css:'k-upd'};

function filePathLabel(file: FileSummary, cwd: string): string {
  const source = relPath(file.path, cwd);
  return file.move_path ? source + ' → ' + relPath(file.move_path, cwd) : source;
}

function latestTaskActivity(s: Session): {text: string; waiting?: boolean} {
  const t = s.turns.at(-1);
  const preview = t?.activity_preview;
  const latest = t?.dsh_external?.at(-1) || (preview?.kind === 'external'
    ? {seq:0, status:preview.status, scheduled:preview.scheduled, reply:preview.text} : undefined);
  if (latest) return {text:[nativeTitle(latest), cleanActivityLine(latest.reply)].filter(Boolean).join(tr('：')),
    waiting:latest.status==='running'};
  const events = t?.events?.length ? t.events : preview && preview.kind !== 'external' ? [preview] : [];
  const commands = t?.cmd_count ?? events.filter(e => e.kind === 'command').length;
  if (s.status === 'aborted') return {text: tr("任务已中止") + (commands ? tr("，共执行 {0} 条命令", commands) : '')};
  if (s.status === 'completed' || s.status === 'failed') {
    const final = cleanActivityLine(t?.final_message);
    if (final) return {text: final};
    if (s.status === 'failed') {
      const failed = [...events].reverse().find((e): e is CommandEvent => e.kind === 'command' && commandFailed(e));
      return {text: failed ? commandActivity(failed) : tr("执行失败，点击查看日志")};
    }
    const counts = [commands && tr("共执行 {0} 条命令", commands), t?.files?.length && tr("涉及 {0} 个文件", t.files.length)];
    return {text: counts.filter(Boolean).join(tr('，')) || tr("已完成")};
  }
  for (let i = events.length - 1; i >= 0; i--) {
    const ev = events[i];
    if (ev.kind === 'command') return {text: commandActivity(ev)};
    if (ev.kind === 'file_change' && ev.changes.length) {
      const file = ev.changes[0];
      const action = tr((fileKinds.get(file.kind) || updatedFile).label);
      const count = ev === preview && preview.kind === 'file_change' && preview.count || ev.changes.length;
      return {text: action + tr("文件：") + filePathLabel(file, s.cwd) + (count > 1 ? tr(" 等 ") + count + tr(" 个文件") : '')};
    }
    if (ev.kind === 'commentary') {
      const text = cleanActivityLine(ev.text);
      if (text && !/^(?:任务已派发，等待 Codex 启动并写入事件流[.…]*|Task sent\. Waiting for the first Codex event…)$/.test(text)) return {text};
    }
  }
  if (s.status !== 'running') return {text: tr("状态待核实")};
  if (t?.launch_state === 'queued') return {text:document.documentElement.lang === 'en' ? 'Queued for launch' : '等待启动', waiting:true};
  if (t?.launch_state === 'starting') return {text:document.documentElement.lang === 'en' ? 'Starting DSH…' : '正在启动 DSH…', waiting:true};
  return {text: taskExecutor(s) === 'dsh' ? tr("等待 DSH 返回首条活动…") : tr("等待 Codex 启动并写入活动…"), waiting:true};
}

function taskTitle(session: Session): string {
  if (session.display_title) return session.display_title;
  const firstLine = (session.first_prompt || session.turns[0]?.prompt || '').trim().split('\n', 1)[0].trim();
  const shortened = firstLine.replace(/^请(?=.{2})/u, '')
    .replace(/^在当前工作目录中[，,]\s*(?=(?:读取|检查|定位)(?:文件|README))/u, '');
  return shortened || firstLine || executorLabel(session.executor) + tr(" 任务");
}

function conversationRow(session: Session, list: string, selectButton: string): string {
  if (!session.dispatch_ids?.length) return selectButton;
  return `<div class="conversation-row">${selectButton}<button type="button" class="conversation-more"
    data-more-session="${esc(session.session_id)}" data-row="${esc(rowKey(session))}" data-list="${list}" aria-label="${tr("{0}的更多操作", esc(taskTitle(session)))}"
    aria-haspopup="menu" aria-controls="conversation-menu" aria-expanded="false" title="${tr("更多操作")}">
    <svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><circle cx="8" cy="3" r="1.35"/><circle cx="8" cy="8" r="1.35"/><circle cx="8" cy="13" r="1.35"/></svg></button></div>`;
}

function turnModel(turn?: Turn): string {
  if (!turn) return '';
  const actual = turn.model_display || turn.model;
  if (actual && turn.model_inherited) return tr("上轮记录 · ") + actual;
  const requested = turn.launch_codex_model;
  if (actual && requested && actual !== requested) return tr("请求 ") + requested + tr(" / 运行记录 ") + actual;
  return actual || (requested ? tr("请求 ") + requested : '');
}

const firstStart = (s: Session) => s.first_started_ms ?? s.turns[0]?.started_ms;
const roundCount = (s: Session) => s.turn_count ?? s.turns.length;
const titleGroups = new Map<string,Session[]>();
function titleGroup(s: Session): string {
  return JSON.stringify([s.project_key || s.cwd || s.project, taskTitle(s), Math.floor((firstStart(s) ?? 0)/60000)]);
}
function sessionMeta(session: Session): string {
  const started = firstStart(session);
  const matching = started == null ? [] : titleGroups.get(titleGroup(session)) || [];
  const ties = matching.filter(s => Math.floor(firstStart(s)! / 1000) === Math.floor(started! / 1000));
  let suffix = '';
  if (ties.length > 1) {
    let width = 4;
    const id = session.session_id;
    while (width < id.length && ties.some(s => s !== session && s.session_id.slice(-width) === id.slice(-width))) width++;
    suffix = tr('（ID {0}）',id.slice(-width));
  }
  let time = '—';
  if (started != null) {
    const date = new Date(started);
    const pad = (n: number) => String(n).padStart(2, '0');
    const prefix = date.toDateString() === new Date().toDateString() ? '' : pad(date.getMonth()+1) + '-' + pad(date.getDate()) + ' ';
    time = prefix + pad(date.getHours()) + ':' + pad(date.getMinutes())
      + (matching.length > 1 ? ':' + pad(date.getSeconds()) : '');
  }
  const last = session.turns.at(-1);
  const model = last ? turnModel(last) : session.model || '';
  const rounds = tr('{0} 轮', roundCount(session)) + (session.direction === 'local_codex' ? tr("（独立 Codex）") : '');
  const modelHtml = model ? '<span class="model"><span class="long-model">' + tr("，") + esc(model)
    + '</span><span class="short-model">' + tr("，") + esc(model.replace(/^DeepSeek-/, 'DS-')) + '</span></span>' : '';
  return '<span class="session-fields' + (suffix ? ' same-second' : '') + '" title="'
    + esc([time + suffix, model, rounds].filter(Boolean).join(tr('，'))) + '"><span class="when">'
    + esc(time + suffix) + '</span>' + modelHtml + '<span class="rounds">' + tr("，") + rounds + '</span></span>';
}

function speedHint(speed: CodexSpeed, enabled: boolean): string {
  const value = enabled ? 'Fast' : tr("标准");
  const target = enabled ? tr("标准") : 'Fast';
  const description = speed === 'inherit' ? tr("跟随项目配置，当前为{0}", value) : tr("当前对话使用{0}速度", value);
  return tr("{0}。点击后将设为 {1}。", description, target);
}

function choiceFastEnabled(pending: NonNullable<DashboardState['pending_choice']>): boolean {
  return choiceSpeedDraft?.dispatchId === pending.dispatch_id
    ? choiceSpeedDraft.fast : (pending.codex_speed ?? state.next_codex_speed) === 'fast';
}

let lastConfirmedAt = Date.now();
let clockFrozen = false;
let paintQuota: ReturnType<typeof wireQuota>;
let quotaClockOffset: number | undefined;

function updateQuota() {
  paintQuota?.(state.codex_quota, quotaClockOffset == null ? Date.now() : quotaClockOffset + performance.now());
}

function displayTime(): number {
  return clockFrozen ? lastConfirmedAt : Date.now();
}

function freezeClocks(frozen: boolean): void {
  if (clockFrozen === frozen) return;
  clockFrozen = frozen;
  document.documentElement?.classList.toggle('clocks-frozen', frozen);
  updateLiveTimers();
  updateQuietTimes();
  paintRunningMeters();
}

function updateQuietTimes(): void {
  document.querySelectorAll<HTMLElement>('.quiet-time').forEach((el) => {
    const seconds = (displayTime() - Number(el.dataset.since)) / 1000;
    el.textContent = seconds >= 15 ? tr('，') + tr("距上次更新 ") + fmtDur(seconds) : '';
  });
}

function runLabel(model: string | undefined, effort: string | undefined, status: string, fast = false): string {
  const waiting = status === 'running';
  const knownModel = model && !['unknown', 'config default'].includes(model);
  if (waiting && !knownModel && !effort && !fast) return `<span class="model-tag">${tr("正在获取模型信息…")}</span>`;
  const name = knownModel ? model : waiting ? tr("模型待确认") : tr("模型未记录");
  const level = effort ? effort.replace(/^./, c => c.toUpperCase()) : waiting ? tr("强度待确认") : tr("强度未记录");
  const bolt = fast ? '<span class="run-fast" role="img" aria-label="Codex Fast" title="Codex Fast"><svg viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="m9.8 1-7 8.4h4.5l-1.1 5.7 7.1-9H8.9z"/></svg></span>' : '';
  return `<span class="model-tag" title="${esc(name)}${tr("（{0}）",esc(level))}">${esc(name)}${tr("（{0}）",esc(level))}${bolt}</span>`;
}

function relPath(full: string, cwd: string): string {
  if (!cwd) return full;
  const nf = full.replace(/\\/g, '/');
  const nc = cwd.replace(/\\/g, '/').replace(/\/$/, '');
  return nf.toLowerCase().startsWith(nc.toLowerCase() + '/') ? nf.slice(nc.length + 1) : full;
}

function fmtDur(s: number | null | undefined): string {
  if (s == null || Number.isNaN(s)) return '';
  const sec = Math.max(0, Math.floor(s));
  const m = Math.floor(sec / 60);
  const r = sec % 60;
  return m > 0 ? tr("{0}分{1}秒", m, String(r).padStart(2, '0')) : tr("{0}秒", r);
}

function fmtClock(ts: string | undefined): string {
  if (!ts || ts === '-') return '';
  return ts.length >= 16 ? ts.slice(5, 16) : ts;
}

function formatInline(raw: string): string {
  // Extract inline code spans first so markdown syntax inside backticks is untouched
  const codes: string[] = [];
  let text = raw.replace(/`([^`]+)`/g, (_m, code: string) => {
    const idx = codes.length;
    codes.push(`<code class="inline-code">${esc(code)}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });
  text = esc(text);
  // Markdown links [label](<path>) or [label](path)
  text = text.replace(/\[([^\]]+)\]\(&lt;([^&]+)&gt;\)/g, '<code class="inline-code">$1</code>');
  text = text.replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<code class="inline-code">$1</code>');
  // Bold / italic / strikethrough
  text = text.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  text = text.replace(/~~([^~]+)~~/g, '<del>$1</del>');
  text = text.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?:;]|$)/g, '$1<em>$2</em>');
  text = text.replace(/\u0000CODE(\d+)\u0000/g, (_m, i: string) => codes[Number(i)] || '');
  return text;
}

function splitTableRow(line: string): string[] {
  const s = line.trim().replace(/^\|/, '').replace(/\|$/, '');
  const cells: string[] = [];
  let cur = '';
  let inCode = false;
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i];
    if (ch === '`') {
      inCode = !inCode;
      cur += ch;
    } else if (ch === '|' && !inCode) {
      cells.push(cur.trim());
      cur = '';
    } else {
      cur += ch;
    }
  }
  cells.push(cur.trim());
  return cells;
}

function isTableDivider(line: string): boolean {
  const t = line.trim();
  if (!t.includes('-')) return false;
  return /^\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?$/.test(t);
}

const richTextCache = new Map<string, string>();
let richTextChars = 0;
function formatRichText(text: string): string {
  if (!text) return '';
  const existing = richTextCache.get(text);
  if (existing !== undefined) return existing;
  const html = formatRichBody(text);
  const chars = text.length + html.length;
  if (chars <= 128_000) {
    while (richTextCache.size >= 256 || richTextChars + chars > 1_000_000) {
      const [key, value] = richTextCache.entries().next().value!;
      richTextCache.delete(key);
      richTextChars -= key.length + value.length;
    }
    richTextCache.set(text, html);
    richTextChars += chars;
  }
  return html;
}

function formatRichBody(text: string): string {
  if (!text) return '';
  const lines = text.replace(/\r\n/g, '\n').trim().split('\n');
  const out: string[] = [];
  const listPattern = /^(\s*)([-*]|\d+\.)\s+(\S.*)$/;
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    i += 1;
    const trimmed = line.trim();

    if (!trimmed) continue;

    // Fenced code block
    const fence = trimmed.match(/^```(\S*)/);
    if (fence) {
      const buf: string[] = [];
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        buf.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      const code = buf.join('\n'), language = fence[1].toLowerCase();
      out.push(['diff', 'patch'].includes(language)
        ? `<pre class="diff-view md-code"><code>${diffRows(code)}</code></pre>`
        : `<pre class="md-code"><code>${highlightCode(code, language)}</code></pre>`);
      continue;
    }

    // Horizontal rule
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      out.push('<hr class="md-hr" />');
      continue;
    }

    // Headings
    const heading = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      const lvl = Math.min(4, heading[1].length);
      out.push(`<h${lvl + 1} class="md-h md-h${lvl}">${formatInline(heading[2])}</h${lvl + 1}>`);
      continue;
    }

    // GFM Table
    if (trimmed.includes('|') && i < lines.length && isTableDivider(lines[i])) {
      const headers = splitTableRow(trimmed);
      i += 1;
      const rows: string[][] = [];
      while (i < lines.length) {
        const rowLine = lines[i].trim();
        if (!rowLine || !rowLine.includes('|')) break;
        rows.push(splitTableRow(rowLine));
        i += 1;
      }
      const thHtml = headers.map((h) => `<th>${formatInline(h)}</th>`).join('');
      const bodyHtml = rows
        .map((r) => `<tr>${headers.map((_h, ci) => `<td>${formatInline(r[ci] ?? '')}</td>`).join('')}</tr>`)
        .join('');
      out.push(
        `<div class="table-wrap"><table class="md-table"><thead><tr>${thHtml}</tr></thead><tbody>${bodyHtml}</tbody></table></div>`
      );
      continue;
    }

    // Blockquote
    if (trimmed.startsWith('>')) {
      const qLines = [trimmed.replace(/^>\s?/, '')];
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        qLines.push(lines[i].trim().replace(/^>\s?/, ''));
        i += 1;
      }
      out.push(`<blockquote class="md-quote">${formatInline(qLines.join(' '))}</blockquote>`);
      continue;
    }

    // Unordered or ordered list (with nested indent support)
    let item = line.match(listPattern);
    if (item) {
      const ordered = /^\d+\.$/.test(item[2]);
      const tag = ordered ? 'ol' : 'ul';
      const items: string[] = [];
      while (true) {
        const nested = item[1].length >= 2;
        items.push(`<li${nested ? ' class="nested-li"' : ''}>${formatInline(item[3])}</li>`);
        if (i === lines.length) break;
        item = lines[i].match(listPattern);
        if (!item || (item[1].length === 0 && /^\d+\.$/.test(item[2]) !== ordered)) break;
        i += 1;
      }
      out.push(`<${tag} class="rich-list${ordered ? ' ordered' : ''}">${items.join('')}</${tag}>`);
      continue;
    }

    // Normal paragraph (merge consecutive plain lines, respecting explicit line breaks)
    const para = [formatInline(trimmed)];
    while (i < lines.length) {
      const cur = lines[i];
      const ct = cur.trim();
      if (
        !ct ||
        ct.startsWith('```') ||
        ct.startsWith('>') ||
        /^(#{1,4})\s+/.test(ct) ||
        /^(-{3,}|\*{3,}|_{3,})$/.test(ct) ||
        listPattern.test(cur) ||
        (ct.includes('|') && i + 1 < lines.length && isTableDivider(lines[i + 1]))
      ) {
        break;
      }
      para.push(formatInline(ct));
      i += 1;
    }
    out.push(`<p>${para.join('<br />')}</p>`);
  }
  return out.join('');
}

// A native DSH schedule can be running long after its dispatch completed.
// Never substitute the original worker's token for a scheduled round.
function stoppable(turn?: Turn) {
  if (!turn?.dispatch_id) return;
  const scheduled = !!turn.dsh_external_running;
  const token = scheduled ? turn.dsh_schedule_token :
    (turn.status === 'running' || turn.worker_running) ? turn.cancel_token : undefined;
  if (typeof token !== 'string' || !token) return;
  const key = scheduled ? JSON.stringify(['schedule',turn.dispatch_id,token]) : token;
  return {scheduled, key, token, id:turn.dispatch_id};
}

function captureExpanded(): void {
  expandedKeys.clear();
  document.querySelectorAll<HTMLDetailsElement>('details[data-key]').forEach((el) => {
    const k = el.dataset.key;
    if (!k) return;
    if (el.open) expandedKeys.add(k);
    if (el.dataset.call) commandExpansion.set(k, el.open);
  });
}

// Preserve an expanded command's finish animation across feed replacements.
// Patch the changed turn in place. Native disclosures, editors and unrelated log rows
// retain their DOM identity while an output arrives or another event is appended.
function patchLogNode(old: Node, fresh: Node): void {
  if (old.isEqualNode(fresh)) return;
  if (!(old instanceof HTMLElement) || !(fresh instanceof HTMLElement)) {
    if (old.nodeType === Node.TEXT_NODE && fresh.nodeType === Node.TEXT_NODE) old.nodeValue = fresh.nodeValue;
    else old.parentNode!.replaceChild(fresh, old);
    return;
  }
  if (old.tagName !== fresh.tagName || old.dataset.key !== fresh.dataset.key || old.dataset.editor !== fresh.dataset.editor) {
    old.replaceWith(fresh);
    return;
  }
  // IntersectionObserver owns this flag and only reports changes in visibility.
  if (old.hasAttribute('data-children') && fresh.hasAttribute('data-children')) return;
  for (const attr of Array.from(old.attributes)) {
    if (attr.name !== 'data-offscreen' && !fresh.hasAttribute(attr.name)) old.removeAttribute(attr.name);
  }
  for (const attr of Array.from(fresh.attributes)) if (old.getAttribute(attr.name) !== attr.value) old.setAttribute(attr.name, attr.value);
  const children = Array.from(fresh.childNodes);
  children.forEach((child, index) => {
    const current = old.childNodes[index];
    if (current) patchLogNode(current, child);
    else old.appendChild(child);
  });
  while (old.childNodes.length > children.length) old.lastChild!.remove();
}

function replaceCommandFeed(feed: HTMLElement, rounds: string[], sameTask: boolean): void {
  function updateRows() {
    if (!sameTask || !feed.ownerDocument || feed.children.length !== lastRoundMarkup.length) {
      feed.innerHTML = rounds.join('');
      return;
    }
    for (let i = 0; i < rounds.length; i++) {
      const old = feed.children.item(i);
      if (!old) feed.insertAdjacentHTML('beforeend', rounds[i]);
      else if (rounds[i] !== lastRoundMarkup[i]) {
        const template = feed.ownerDocument.createElement('template');
        template.innerHTML = rounds[i].trim();
        patchLogNode(old, template.content.firstElementChild!);
      }
    }
    while (feed.children.length > rounds.length) feed.lastElementChild!.remove();
  }
  const motion = new Map<string, { from: string; start: number }>();
  const selector = '.trace-drawer[open] .step-box[open][data-call]';
  const now = Date.now();
  feed.querySelectorAll<HTMLElement>(selector).forEach(box => {
    const key = box.dataset.key;
    if (!key) return;
    const fill = box.querySelector('.is-waiting .command-track i');
    if (fill) {
      const style = getComputedStyle(fill);
      motion.set(key, { from: style.clipPath, start: now });
    } else if (box.dataset.finishStart) {
      const start = Number(box.dataset.finishStart);
      if (now - start < 640) motion.set(key, { from: box.style.getPropertyValue('--activity-from'), start });
    }
  });
  // Keep the live input (including IME composition) attached while replacing the transcript.
  const input = document.activeElement?.matches('textarea') ? document.activeElement as HTMLTextAreaElement : null;
  if (input?.dataset.editor && feed.contains(input)) {
    const start = input.selectionStart, end = input.selectionEnd, direction = input.selectionDirection;
    const move = (parent: HTMLElement & {moveBefore?: (node: Node, before: Node | null) => void}, before: Element | null) => {
      if (parent.moveBefore) parent.moveBefore(input, before);
      else parent.insertBefore(input, before);
    };
    input.before(input.cloneNode(false));
    move(feed.parentElement!, feed.nextElementSibling);
    updateRows();
    const slot = feed.querySelector<HTMLTextAreaElement>(`textarea[data-editor="${CSS.escape(input.dataset.editor)}"]`);
    if (slot) {
      move(slot.parentElement!, slot);
      slot.remove();
      if (document.activeElement !== input) {
        input.focus({preventScroll:true});
        input.setSelectionRange(start, end, direction);
      }
    } else input.remove();
  } else updateRows();
  if (!motion.size) return;
  feed.querySelectorAll<HTMLElement>(selector).forEach(box => {
    const previous = motion.get(box.dataset.key || '');
    if (!previous || !box.querySelector('[role="progressbar"][aria-valuenow="100"]')) return;
    box.dataset.finishStart = String(previous.start);
    box.style.setProperty('--activity-from', previous.from);
    box.style.setProperty('--finish-offset', (previous.start - Date.now()) + 'ms');
    box.classList.add('is-settling');
  });
}

type TurnMeter = { turn?: Turn; seconds: number; units: number; sampledAt: number; finishAt?: number };
const turnMeters = new Map<string, TurnMeter>();
const finishDuration = 1400;

// Use broad task families. A longer-than-expected run can outgrow its initial family.
function taskFamily(prompt = ''): 'read' | 'change' | 'large' | 'general' {
  if (/只读|仅.{0,3}(读取|查看)|read[- ]only/i.test(prompt)) return 'read';
  if (/重构|迁移|全量|端到端|全项目|跨模块|\b(refactor|migrat\w*|end.to.end)\b/i.test(prompt)) return 'large';
  if (/修复|实现|开发|修改|构建|部署|\b(implement|fix|build|deploy)\b/i.test(prompt)) return 'change';
  if (/读取|查看|列出|概述|总结|查找|\b(read|list|summari[sz]e|inspect)\b/i.test(prompt)) return 'read';
  return 'general';
}

let estimateSessions: Session[] | undefined;
const durationSamples = new Map<string, number[]>();

function estimatedSeconds(turn: Turn, executor: Executor, sessions: Session[]): number {
  const family = taskFamily(turn.prompt);
  const listedSteps = (turn.prompt || '').match(/(?:^|\n)\s*\d{1,2}[.、)]/g)?.length || 0;
  const prior = { read:30, general:65, change:110, large:210 }[family]
    * (1 + .15 * Math.min(4, Math.max(0, listedSteps - 1)));
  const commands = turn.cmd_count || 0;
  const cacheKey = JSON.stringify([executor, family, commands]);
  if (estimateSessions !== sessions) {
    estimateSessions = sessions;
    durationSamples.clear();
  }
  let samples = durationSamples.get(cacheKey);
  if (!samples) {
    samples = [];
    for (const session of sessions) {
      for (const past of session.turns) {
        if (past.status === 'completed' && (past.executor || session.executor || 'codex') === executor
            && past.duration_s && past.duration_s > 0 && Number.isFinite(past.duration_s)
            && taskFamily(past.prompt) === family && (past.cmd_count || 0) >= commands * .65) {
          samples.push(past.duration_s);
        }
      }
    }
    samples.sort((a,b) => a-b);
    durationSamples.set(cacheKey, samples);
  }
  const mid = Math.floor(samples.length / 2);
  const median = samples.length ? (samples[mid] + samples[Math.floor((samples.length-1)/2)]) / 2 : prior;
  const weight = Math.min(.85, samples.length / (samples.length + 2));
  const typical = samples.length < 3 ? Math.min(median, prior * 4) : median;
  const baseline = prior + (typical - prior) * weight;
  // Early calls can expose a multi-step investigation even in a short read-only prompt.
  const observedWork = 12 + Math.min(4, commands) * 5 + commands * 5 + (turn.files?.length || 0) * 4;
  return Math.max(baseline, observedWork);
}

function elapsedUnits(meter: TurnMeter, now: number): number {
  return meter.units + Math.max(0, now - meter.sampledAt) / (meter.seconds * 1000);
}

function meterPercent(meter: TurnMeter, now: number): number {
  const units = elapsedUnits(meter, now);
  // Even pacing to 74% at the estimated duration, then a continuous, slower tail.
  const tail = Math.log1p(Math.max(0, units - 1) * 70/25);
  return 4 + 70 * Math.min(1, units) + 25 * tail / (1 + tail);
}

function observeRunningTurn(key: string, turn: Turn | undefined, executor: Executor, sessions: Session[], now: number): TurnMeter {
  // A local rerender between polls must still allow rewinding to the confirmed sample.
  now = Math.min(now, lastConfirmedAt);
  const previous = turnMeters.get(key);
  const seconds = turn ? estimatedSeconds(turn, executor, sessions) : 65;
  // Changing the estimated duration changes only future speed, preserving distance already travelled.
  const units = previous && previous.finishAt == null ? elapsedUnits(previous, now)
    : Math.max(0, now - (turn?.started_ms ?? now)) / (seconds * 1000);
  const meter = { turn, seconds, units, sampledAt:now };
  turnMeters.set(key, meter);
  return meter;
}

function paintRunningMeters(): void {
  if (document.hidden || document.documentElement?.dataset?.panelSuspended === 'true') return;
  const now = displayTime();
  document.querySelectorAll<HTMLElement>('.turn-progress.is-waiting .turn-fill').forEach(fill => {
    const meter = turnMeters.get(fill.dataset.meterKey || '');
    if (!meter || fill.closest?.('[data-offscreen]')) return;
    const percent = meterPercent(meter, now);
    const width = percent + '%';
    fill.getAnimations().forEach(animation => animation.cancel());
    fill.style.width = width;
    if (!clockFrozen && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      const scale = meterPercent(meter, now + 1000) / percent;
      fill.animate([{transform:'scaleX(1)'}, {transform:`scaleX(${scale})`}], {duration:1000, fill:'forwards'});
    }
  });
}

function turnProgressRail(executor: Executor, key: string, meter?: TurnMeter): string {
  const running = !!meter && meter.finishAt == null;
  const finishAt = meter?.finishAt;
  // Running widths and clocks are painted separately so other tasks never invalidate the log.
  const style = finishAt == null ? '--turn-phase:0ms;--turn-width:4%'
    : `--turn-width:${meterPercent(meter!, finishAt)}%;--finish-duration:${finishDuration}ms;--finish-delay:0ms`;
  const sparks = running ? '<span class="turn-sheen"></span><i></i><i></i><i></i><i></i><i></i><i></i>' : '';
  return `<span class="turn-progress${running ? ' is-waiting' : finishAt != null ? ' is-finishing' : ''}" role="progressbar" aria-label="${tr("{0} 任务进度", executorLabel(executor))}"
    ${running ? `aria-valuetext="${tr("执行中")}"` : 'aria-valuenow="100"'} style="${style}">
    <span class="turn-track" aria-hidden="true"><span class="turn-fill" data-meter-key="${esc(key)}">${sparks}</span></span></span>`;
}

function commandProgressRail(waiting: boolean, started?: number | null): string {
  const phase = (started ?? 0) % 3000;
  return `<span class="command-progress${waiting ? ' is-waiting' : ''}" role="progressbar" aria-label="${tr("命令执行进度")}"
    ${waiting ? `aria-valuetext="${tr("等待结果")}" style="--progress-offset:-${phase}ms"` : 'aria-valuenow="100"'}>
    <span class="command-track"><i></i></span>${waiting ? '' : '<span class="command-percent" aria-hidden="true">100%</span>'}</span>`;
}

function setLiveBadge(live: boolean, label: string): void {
  if (!live) freezeClocks(true);
  const root = document.documentElement;
  if (root?.dataset) {
    root.dataset.syncStatus = live ? 'live' : 'offline';
    root.dataset.syncLabelKey = label;
    root.dataset.syncLabel = tr(label);
  }
  const pill = document.getElementById('live-pill');
  const txt = document.getElementById('live-text');
  if (!pill || !txt) return;
  pill.classList.toggle('offline', !live);
  txt.setAttribute?.('data-label', label);
  txt.textContent = tr(label);
}

function fmtCompactTok(n: number): string {
  if (n === 0) return '0';
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}

type CompactOperation = 'start' | 'queue' | 'cancel';
const compactPending = new Set<string>();
let confirmCompact = '';
let compactError = '';

async function requestCompact(turn: Turn, operation: CompactOperation, key: string): Promise<void> {
  if (!turn.compact_action || compactPending.has(key)) return;
  compactPending.add(key);
  confirmCompact = compactError = '';
  const args = {dispatch_id:turn.dispatch_id, conversation_id:turn.conversation_id,
    session_id:turn.native_session_id, turn_id:turn.compact_action.turn_id, action:operation};
  renderContext(turn, turn.executor || 'codex');
  try {
    let result: {state?:string; error?:string} | undefined;
    if (isWebMode) {
      const response = await fetch('/api/dispatch/compact', {method:'POST',
        headers:{'Content-Type':'application/json', 'X-Monitor-Action':'compact'}, body:JSON.stringify({...args,executor:turn.executor})});
      result = await response.json();
    } else if (app && connected) {
      const reply = await app.callServerTool({name:turn.executor==='dsh'?'compact_dsh_context':'compact_codex_context', arguments:args});
      result = reply.structuredContent as typeof result;
    }
    if (!result?.state || result.error) throw Error(result?.error || tr("请重新加载 Monitor MCP 后重试"));
    if (turn.compact_action && ['queued','running','idle'].includes(result.state)) {
      turn.compact_action.state = result.state as 'queued' | 'running' | 'idle';
      turn.compact_action.error = '';
    }
  } catch (error) {
    if (document.getElementById('codex-context')?.dataset.turn === key) {
      compactError = error instanceof Error ? error.message : tr("压缩请求失败，请重试");
    }
  } finally {
    compactPending.delete(key);
    lastFingerprint = '';
    quietPolls = 0;
    render();
    void pollNow();
  }
}

function renderContext(turn?: Turn, executor?: Executor): void {
  const bar = document.getElementById('codex-context') as HTMLDetailsElement | null;
  if (!bar) return;
  const dsh = executor==='dsh';
  const context = dsh ? turn?.dsh_context : executor === 'codex' ? turn?.codex_context : undefined;
  const {used, window: limit, updated_ms, compactions = 0} = context || {};
  const action = ((dsh && !!turn?.dsh_delivery) || executor === 'codex') && turn?.dispatch_id && turn.native_session_id && turn.conversation_id
    && (!hostConversation || turn.conversation_id === hostConversation) && !demoMode ? turn.compact_action : undefined;
  const running = turn?.status === 'running' || !!turn?.worker_running;
  const compacting = action?.state === 'running' || (context?.compacting && running);
  const queued = action?.state === 'queued';
  const canCompact = !!action && !compacting && action.state !== 'completed' && (queued || running || turn?.can_continue);
  const measured = !compacting && typeof used === 'number' && Number.isSafeInteger(used) && used >= 0
    && typeof limit === 'number' && Number.isSafeInteger(limit) && limit > 0;
  bar.hidden = !(dsh && typeof used==="number") && !measured && !compacting && !compactions && !canCompact;
  const key = bar.hidden ? '' : JSON.stringify([turn?.dispatch_id || turn?.turn_id, action?.turn_id]);
  if (bar.dataset.turn !== key) {
    bar.open = false;
    bar.dataset.turn = key;
    confirmCompact = compactError = '';
    delete bar.dataset.revision;
  }
  if (bar.hidden || !turn) return;
  const operation: CompactOperation = queued ? 'cancel' : running ? 'queue' : 'start';
  const busy = compactPending.has(key);
  if (!canCompact || confirmCompact !== key + operation) confirmCompact = '';
  const confirming = !!confirmCompact;
  const revision = JSON.stringify([language, used, limit, updated_ms, compacting, compactions, action, canCompact,
    operation, busy, confirming, compactError]);
  if (bar.dataset.revision === revision) return;
  bar.dataset.revision = revision;
  const percent = measured ? Math.min(100, 100 * used / limit) : 0;
  const high = percent >= 85;
  const warn = percent >= 70;
  bar.dataset.tone = high ? 'high' : warn ? 'warn' : 'normal';
  bar.querySelector('.ctx-label')!.textContent = tr("上下文");
  bar.querySelector('summary')!.title = dsh ? tr('使用 DSH 上报的上下文估算。') : tr("按 Codex 最新上报的用量估算。达到 70% 和 85% 时提醒，自动压缩时机由 Codex 决定。");
  bar.querySelector('strong')!.textContent = compacting ? tr("正在压缩…") :
    measured ? Number(percent.toFixed(1)) + '%' : dsh && typeof used==='number'? used.toLocaleString()+' tokens' : compactions ? tr("已压缩") : tr("待上报");
  const meter = bar.querySelector('meter')!;
  meter.hidden = !measured;
  meter.value = percent;
  bar.querySelector('.ctx-hint')!.textContent = compacting ? '' : queued ? tr("已排队") :
    action?.state === 'failed' ? tr("压缩失败") : high ? tr("建议压缩") : warn ? tr("留意余量") :
    compactions && measured ? tr("已压缩 {0} 次", compactions) : '';
  const counts = measured ? [
    tr("已用 {0}", used.toLocaleString('en-US')), tr("剩余 {0}", Math.max(0, limit - used).toLocaleString('en-US')),
    tr("上限 {0} tokens", limit.toLocaleString('en-US')),
  ] : [];
  bar.querySelector('.ctx-counts')!.innerHTML = counts.map(label => '<span>' + esc(label) + '</span>').join('');
  const meta: string[] = [];
  if (dsh && turn.dsh_context?.estimated && measured) meta.push('≈ '+used.toLocaleString()+' / '+limit.toLocaleString());
  if (compactions) meta.push(tr("本轮压缩 {0} 次", compactions));
  if (updated_ms && !compacting) meta.push(tr("更新于 {0}", new Date(updated_ms).toLocaleTimeString(
    language === 'en' ? 'en-US' : 'zh-CN', {hour12:false})));
  bar.querySelector('.ctx-meta')!.textContent = meta.join(tr('，'));
  const info = bar.querySelector<HTMLElement>('.ctx-info')!;
  const error = compactError || action?.error;
  info.classList.toggle('ctx-error', !!error && !confirming);
  info.textContent = confirming ? (running ? tr("本轮正常结束后生成摘要，可能消耗额度。已自动压缩则跳过。") :
    tr("Codex 将用摘要替换较早的上下文，可能消耗额度。")) :
    error || (compacting ? tr("Codex 正在整理对话，完成后将更新用量。") :
    queued ? tr("本轮结束后压缩，不打断当前任务。") :
    !measured ? (compactions ? tr("等待 Codex 上报压缩后的用量。") : tr("等待 Codex 上报上下文用量。")) :
    !action && !turn.dispatch_id && !demoMode ? tr("独立会话请在原 Codex 客户端压缩。") :
    high ? tr("继续同一任务时可以压缩上下文，切换任务时建议新建会话。") : '');
  if(dsh && (confirming || !error && (compacting || !measured && !queued))) {
    info.textContent = confirming ? (running ? tr('仅在本轮结束且没有新输入时压缩，可能消耗额度。') : tr('DSH 将压缩较早的对话，可能消耗额度。')) :
      compacting ? tr('DSH 正在整理对话，完成后将更新用量。') : tr('等待 DSH 上报上下文用量。');
  }
  const btn = bar.querySelector<HTMLButtonElement>('#ctx-compact')!;
  const dismiss = bar.querySelector<HTMLButtonElement>('#ctx-dismiss')!;
  dismiss.hidden = !confirming;
  btn.hidden = !canCompact;
  btn.disabled = busy;
  btn.classList.toggle('confirm', confirming);
  btn.textContent = busy ? tr("提交中…") : queued ? tr("取消排队") : confirming ?
    (running ? tr("确认排队") : tr("确认压缩")) : tr("手动压缩");
  const reset = () => { confirmCompact = ''; renderContext(turn, executor); };
  dismiss.onclick = () => { reset(); btn.focus(); };
  bar.ontoggle = () => { if (!bar.open && confirmCompact) reset(); };
  btn.onclick = () => {
    if (!bar.open || bar.dataset.turn !== key || busy || !canCompact) return;
    if (queued || confirming) void requestCompact(turn, operation, key);
    else {
      confirmCompact = key + operation;
      renderContext(turn, executor);
    }
  };
}

function usageSummary(tokens: TokenStats): string {
  const percent = typeof tokens.input === 'number' && tokens.input > 0 && typeof tokens.cached === 'number'
    ? tr("，缓存占比 ") + Math.round(tokens.cached / tokens.input * 100) + '%' : '';
  return fmtCompactTok(tokens.total) + ' tokens' + percent;
}

function usageDetails(tokens: TokenStats | null, sessionTotal: number | undefined, key: string): string {
  if ((!tokens || typeof tokens.total !== 'number') && !(sessionTotal && sessionTotal > 0)) return '';
  const counts: [string, number | undefined][] = [];
  let summary: string;
  if (tokens && typeof tokens.total === 'number') {
    const scope = {request: tr("最近一次调用"), turn: tr("本轮合计"), session: tr("会话累计")}[tokens.scope!] || tr("已记录用量");
    summary = scope + ' ' + usageSummary(tokens);
    counts.push([tr("总计"), tokens.total], [tr("输入"), tokens.input], [tr("其中缓存命中"), tokens.cached],
      [tr("输出"), tokens.output], [tr("其中推理"), tokens.reasoning]);
    if (sessionTotal && tokens.scope !== 'session') counts.push([tr("会话累计"), sessionTotal]);
  } else {
    summary = tr("会话累计 ") + fmtCompactTok(sessionTotal!) + ' tokens';
    counts.push([tr("会话累计"), sessionTotal]);
  }
  const values = counts.filter(([, n]) => typeof n === 'number').map(([name, n]) =>
    `<div><dt>${name}</dt><dd>${n!.toLocaleString('en-US')}</dd></div>`).join('');
  return `<details class="usage-details" data-key="${esc(key)}" ${expandedKeys.has(key) ? 'open' : ''}><summary>${summary}</summary><dl>${values}</dl></details>`;
}

function applyTheme(theme: string | undefined): void {
  const mode = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', mode);
  const themeBtn = document.getElementById('theme-btn');
  const menuTheme = document.getElementById('menu-theme');
  const themeIcon = mode === 'dark' ? SUN_SVG : MOON_SVG;
  const themeAction = mode === 'dark' ? tr("切换浅色主题") : tr("切换深色主题");
  if (themeBtn) {
    themeBtn.innerHTML = themeIcon;
    themeBtn.title = themeAction;
  }
  if (menuTheme) {
    menuTheme.innerHTML = themeIcon;
    menuTheme.append(mode === 'dark' ? tr("切换浅色") : tr("切换深色"));
    menuTheme.title = themeAction;
    menuTheme.setAttribute('aria-label', themeAction);
  }
  if (app) {
    try {
      applyDocumentTheme(mode);
    } catch {
      // Ignore
    }
  }
}

let executorFilter: 'all' | Executor = 'all';

function matchesSearch(s: Session): boolean {
  if (executorFilter !== 'all' && (s.executor || 'codex') !== executorFilter) return false;
  const q = searchQuery.trim().toLowerCase();
  if (!q || state.history_query?.toLowerCase() === q) return true;
  const blob = s.session_id + ' ' + (s.dispatch_ids || []).join(' ') + ' ' + s.project + ' ' + (s.display_title || '') + ' ' + s.cwd + ' ' + s.model + ' ' + s.turns.map((t) => t.prompt + ' ' + t.final_message).join(' ');
  return blob.toLowerCase().includes(q);
}

// Native session IDs are shared across conversations. Only transport APIs
// receive the raw ID. Every selection, menu and scroll position uses the row.
function rowKey(session: Session, id = session.session_id): string {
  return JSON.stringify([session.executor || 'codex', session.conversation_id || '', id]);
}

let selectedKey: string | null = null;
let selectedSid: string | null = null;
function setSelection(session?: Session) {
  selectedKey = session ? rowKey(session) : null;
  selectedSid = session?.session_id ?? null;
}

function matchesDispatch(session: Session, dispatchId: string): boolean {
  return session.session_id === dispatchId || !!session.dispatch_ids?.includes(dispatchId)
    || session.turns.some((turn) => turn.dispatch_id === dispatchId);
}

function findPinnedSession(sessions: Session[]): Session | undefined {
  if (!pinnedTarget) return;
  const { dispatchId, sessionId } = pinnedTarget;
  return (dispatchId ? sessions.find((s) => matchesDispatch(s, dispatchId)) : undefined)
    || sessions.find((s) => s.session_id === sessionId);
}

function runningKey(session: Session): string {
  const turn = session.turns[session.turns.length - 1];
  return turn?.dispatch_id ? `dispatch:${turn.dispatch_id}` : `${session.session_id}:${turn?.turn_id || ''}`;
}

function findPinnedTurn(session: Session, dispatchId?: string): Turn | undefined {
  const latest = session.turns[session.turns.length - 1];
  if (!dispatchId) return latest;
  return session.turns.find((turn) => turn.dispatch_id === dispatchId)
    || (session.session_id === dispatchId && !latest?.dispatch_id ? latest : undefined);
}

function rememberEditor(input: HTMLTextAreaElement): void {
  if (lastRenderedSid && input?.dataset.editor) editorPositions.set(lastRenderedSid, {editor:input.dataset.editor,
    start:input.selectionStart, end:input.selectionEnd, direction:input.selectionDirection});
}

async function loadSelectedDetail(session: Session, refreshDeck = false): Promise<void> {
  // Keep the existing page, search results and scroll positions. A stale response
  // cannot replace another selection, even when the user goes A → B → A.
  const epoch = ++stateEpoch;
  detailEpoch = epoch;
  const row = rowKey(session);
  const did = session.dispatch_ids?.at(-1) || '';
  const executor = session.executor || 'codex';
  try {
    let data: unknown;
    if (isWebMode) {
      const params = new URLSearchParams({...webHistoryScope(), detail:executor, session_id:session.session_id, dispatch_id:did});
      const resp = await fetch('/api/state?' + params, {cache:'no-store', signal:AbortSignal.timeout(15000)});
      if (!resp.ok) throw Error();
      data = await resp.json();
    } else if (app && connected) {
      const result = await app.callServerTool({name:'get_codex_state', arguments:{
        conversation_id:panelConversation() || state.conversation_id || '', all_history:allHistory,
        detail_executor:executor, session_id:session.session_id, dispatch_id:did,
      }});
      data = result.structuredContent;
    }
    if (epoch !== stateEpoch || row !== selectedKey) return;
    const detail = isDashboardState(data) && data.detail_only && data.sessions?.find(s => rowKey(s) === row);
    const idx = state.sessions?.indexOf(session) ?? -1;
    if (!detail || detail.history_preview || idx < 0 || !state.sessions) throw Error();
    state.sessions[idx] = detail;
    render();
  } catch {
    if (stateEpoch === epoch && row === selectedKey) {
      detailEpoch = 0;
      lastFingerprint = '';
      void pollNow();
    }
  } finally {
    if (detailEpoch === epoch) {
      detailEpoch = 0;
      if (refreshDeck && stateEpoch === epoch) void pollNow();
      else schedulePoll();
    }
  }
}

function selectSession(sessionId: string | null): void {
  const check = choiceChecks.get(state.pending_choice?.dispatch_id || '');
  if (check) check.focusOnStart = false;
  let refresh = !!check;
  targetQuestion = undefined;
  if (document.activeElement?.matches('textarea[data-editor]')) rememberEditor(document.activeElement as HTMLTextAreaElement);
  const scroller = document.getElementById('chat-scroll');
  if (lastRenderedSid && scroller) taskScrollPositions.set(lastRenderedSid, scroller.scrollTop);
  pinnedTarget = null;
  runningAtPinRelease = null;
  const running = state.sessions?.find((s) => s.status === 'running' && matchesSearch(s));
  lastRunningJumpKey = running ? runningKey(running) : '';
  const rows = state.sessions || [];
  const exact = rows.find(s => rowKey(s) === sessionId);
  const matches = exact ? [exact] : rows.filter(s => s.session_id === sessionId);
  if (matches.length > 1) return;
  const selected = matches[0];
  const priorSelection = {key:selectedKey, sid:selectedSid};
  if (state.supports_task_paging && (pollInFlight === stateEpoch || pageFailed)) {
    // A selection on the visible page supersedes a pending or failed page change.
    historyPage = state.history_page ?? 0;
    deckPage = state.deck_page ?? 0;
    pageFailed = false;
    stateEpoch++;
    lastFingerprint = '';
    refresh = !selected?.history_preview || refresh;
  }
  setSelection(selected);
  inspectedSession = selectedKey;
  if (selected && hostConversation && allHistory) {
    const owner = displayOwner(selected);
    const next = owner !== hostConversation ? owner : '';
    if (next !== browseOwner) {
      if (!browseOwner) homeSelection = priorSelection;
      browseOwner = next;
      deckPage = 0;
      listRevision = '';
      deckExpanded = false;
      refresh = !!state.supports_session_detail || refresh;
    }
  }
  if (selected && !matchesSearch(selected)) {
    searchQuery = '';
    executorFilter = 'all';
    document.querySelectorAll<HTMLButtonElement>('#side-exec-filter [data-exec-filter]').forEach(b => {
      b.setAttribute('aria-pressed', String(b.dataset.execFilter === 'all'));
    });
    historyPage = sharedPages() ? deckPage : 0;
    listRevision = '';
    document.querySelectorAll<HTMLInputElement>('#side-search, #picker-search').forEach(input => { input.value = ''; });
    refresh = true;
  }
  if ((app || isWebMode) && !hostConversation) {
    const owner = selected ? displayOwner(selected) : '';
    if (viewedConversation !== owner) { deckPage = 0; listRevision = ''; }
    refresh = refresh || viewedConversation !== owner;
    viewedConversation = owner;
    choiceBusy = false;
    choiceError = '';
  }
  if (selected?.history_preview && state.supports_session_detail && !check) {
    void loadSelectedDetail(selected, refresh);
  } else if (refresh || selected?.history_preview || detailEpoch === stateEpoch && !!detailEpoch) {
    stateEpoch++;
    lastFingerprint = '';
    void pollNow();
  }
  render();
  const position = sessionId && editorPositions.get(sessionId);
  if (position) {
    const input = document.querySelector<HTMLTextAreaElement>(`textarea[data-editor="${CSS.escape(position.editor)}"]`);
    input?.focus({preventScroll:true});
    input?.setSelectionRange(position.start, position.end, position.direction);
  }
}

// Resolve the clicked history row independently of the reply sender or selected card.
function webScheduleTarget(session:Session) {
  if (!isWebMode || demoMode) return;
  const chat=displayOwner(session);
  const token=state.chat_tokens?.[chat];
  if (!chat || typeof token!=='string' || !token ||
      (!allHistory && chat!==(panelConversation() || state.conversation_id)) ||
      !(state.sessions || []).some(s=>s.conversation_id===chat || s.turns.some(t=>t.conversation_id===chat))) return;
  const sid=session.executor==='dsh' ? session.turns.at(-1)?.native_session_id || session.session_id : '';
  return {key:JSON.stringify([rowKey(session),chat,sid]),chat,sid,token};
}
function resolveScheduleTarget(key?:string) {
  const session=state.sessions?.find(s=>key ? webScheduleTarget(s)?.key===key : rowKey(s)===selectedKey);
  const target=session && webScheduleTarget(session);
  if(!target)return;
  const name=state.chat_titles?.[target.chat]?.replace(/\s+/g,' ').trim();
  const label=chatLabel(target.chat,name && name.length>36 ? name.slice(0,36)+'…' : name);
  return {...target,label};
}
async function sendSchedule(chat:string,token:string,data:Record<string,unknown>) {
  const response=await fetch('/api/dsh/schedules',{method:'POST',
    headers:{'Content-Type':'application/json','X-Monitor-Action':'schedules'},
    body:JSON.stringify({conversation_id:chat,chat_token:token,data})});
  const result=await response.json();
  if(!response.ok || result.error || !Array.isArray(result.sessions))throw Error(result.error||'');
  if(data.operation!=='inspect'){lastFingerprint='';void pollNow()}
  return result;
}

function syncRouteUi(followup?: FollowupMode, executor?: Executor, status?: string, multitask = false): void {
  const control = document.getElementById('route-control');
  if (!control) return;
  const pending = state.pending_choice;
  const bound = demoMode || (!!app && !!state.conversation_id && (!hostConversation && viewedConversation === null
    || state.conversation_id === panelConversation() || !!pending && !hostConversation));
  const available = (['codex', 'dsh'] as const).filter(key => state.executors?.[key].available);
  const saved = state.route_executor;
  const effective = saved && (!state.executors || available.includes(saved)) ? saved
    : available.length === 1 ? available[0] : null;
  const route = bound ? effective : null;
  const rail = document.getElementById('route-options');
  if (rail) rail.dataset.slide = switchingRoute && switchingRoute.conversation === state.conversation_id
    ? switchingRoute.executor : route || '';
  const requested = pending?.requested_codex_model;
  const note = document.getElementById('choice-model');
  if (note) {
    note.hidden = !requested;
    note.textContent = requested ? tr("本次指定的 Codex 模型：") + requested : '';
  }
  document.documentElement.setAttribute('data-route', route || 'neutral');
  const brand = document.getElementById('brand-executor');
  const medal = document.getElementById('brand-medal');
  const brandLabel = available.length > 1 ? 'Monitor' : executorLabel(route || undefined);
  if (brand && medal && brand.textContent !== brandLabel) {
    brand.textContent = brandLabel;
    medal.innerHTML = route === 'dsh' ? DSH_SVG : OPENAI_SVG;
  }
  const showRoute = bound && !!route && !pending;
  toolbarModelExecutor = route || 'codex';
  const modelActions = document.getElementById('empty-model-actions');
  const emptyExecutors = emptyModelExecutors();
  if (modelActions) {
    modelActions.hidden = !emptyExecutors.length;
    modelActions.querySelector('span')!.textContent = state.new_chat_defaults ? tr("新对话的默认模型") : tr("当前对话的模型");
    for (const button of modelActions.querySelectorAll<HTMLButtonElement>('[data-empty-model]')) {
      button.hidden = !emptyExecutors.includes(button.dataset.emptyModel as Executor);
    }
  }
  const showModels = bound && (!modelActions || modelActions.hidden)
    && available.includes(toolbarModelExecutor) && !!settingsFor(toolbarModelExecutor).policy;
  const showWorkspace = bound && !!state.conversation_id && !!state.workspace_mode;
  control.hidden = !showRoute && !showModels && !showWorkspace;
  control.classList.toggle('model-only', !showRoute && (showModels || showWorkspace));
  syncWorkspace(showWorkspace);
  const showCodexSpeed = showRoute && route === 'codex';
  document.getElementById('route-fast')!.hidden = !showCodexSpeed;
  const effortButton = document.getElementById('choice-effort') as HTMLButtonElement | null;
  if (effortButton) {
    effortButton.hidden = !bound || !available.includes('codex') || !state.codex_model_policy;
    effortButton.disabled = choiceBusy;
    const level = requested ? pending?.effort : state.next_codex_effort;
    document.getElementById('choice-effort-label')!.textContent = level
      ? tr("Codex 思考强度 ") + level : tr("设置 Codex 思考强度");
  }
  const dshChoice = document.getElementById('choice-dsh-settings') as HTMLButtonElement | null;
  if (dshChoice) {
    dshChoice.hidden = !bound || !available.includes('dsh') || !state.dsh_model_policy || !!requested;
    dshChoice.disabled = choiceBusy;
  }
  if (document.getElementById('model-settings-btn')) {
    syncModelSettings(showModels);
  }
  for (const entry of document.querySelectorAll<HTMLElement>('#defaults-btn, [data-target="defaults-btn"]')) {
    entry.hidden = !app || !state.global_defaults;
  }
  syncDefaultsDialog();
  const fast = pending?.codex_speed || state.next_codex_speed || 'inherit';
  const speedGroup = document.getElementById('choice-speed');
  if (speedGroup && pending) {
    speedGroup.hidden = !available.length;
    const fastGroup = speedGroup.querySelector?.<HTMLElement>('.fast-group');
    if (fastGroup) fastGroup.hidden = !available.includes('codex');
    const value = choiceFastEnabled(pending);
    const toggle = document.getElementById('choice-fast') as HTMLButtonElement;
    toggle.disabled = !bound || choiceBusy || speedGroup.hidden;
    toggle.setAttribute('aria-checked', String(value));
    toggle.title = value ? tr("本单使用 Fast。切换为标准速度后，当前对话会记住选择。") : tr("本单使用标准速度。开启 Fast 后，当前对话会记住选择。");
    toggle.setAttribute('aria-description', toggle.title);
  }
  const unknown = fast === 'inherit' && state.configured_fast == null;
  const enabled = fast === 'fast' || (fast === 'inherit' && state.configured_fast === true);
  const speedDescription = fast === 'inherit' ? tr("随 Codex 配置") : tr("仅当前对话生效");
  document.querySelectorAll<HTMLButtonElement>('[data-fast]').forEach((btn) => {
    btn.disabled = !bound || choiceBusy || state.executors?.codex.available === false;
    btn.setAttribute('data-speed-unknown', String(unknown));
    btn.setAttribute('aria-checked', String(enabled));
    btn.title = `Codex Fast${tr('：')}${unknown ? tr("待确认") : enabled ? tr("开") : tr("关")}${tr('（{0}）', speedDescription)}`;
  });
  document.querySelectorAll<HTMLButtonElement>('[data-reset-speed]').forEach((btn) => {
    btn.hidden = !showCodexSpeed || fast === 'inherit';
    btn.disabled = choiceBusy || !bound || state.executors?.codex.available === false;
  });
  const toolbarFast = control.querySelector?.<HTMLButtonElement>('#route-fast [data-fast]');
  if (toolbarFast) {
    toolbarFast.dataset.source = fast;
    toolbarFast.title = unknown ? tr("跟随项目配置，当前速度待确认。点击开启 Fast。") : speedHint(fast, enabled);
    toolbarFast.setAttribute('aria-label', toolbarFast.title);
  }
  const owner = state.conversation_id;
  const inspectOwner = app && !demoMode && bound && !allHistory && owner && (!hostConversation || hostConversation === owner) ? owner : '';
  bindApprovals(inspectOwner,language==='en',async (data)=>{
    if (!app || !owner || state.conversation_id!==owner || allHistory || (hostConversation && hostConversation!==owner)) throw Error();
    const result=await app.callServerTool({name:'control_dsh_approvals',arguments:{conversation_id:owner,data}},{timeout:380000});
    if(result.isError)throw Error(String(result.structuredContent?.error||''));
    if(data.action!=='inspect'){lastFingerprint='';void pollNow()}
    return result.structuredContent;
  });
  renderInspection(inspectOwner, inspectOwner ? state.dsh_inspection : undefined, language === 'en', async (action,id,revision,data) => {
    if (!app || !owner || state.conversation_id !== owner || allHistory || (hostConversation && hostConversation!==owner)) throw Error();
    const result = await app.callServerTool({name:'control_dsh_watch', arguments:{
      conversation_id:owner, revision, action,data,
    }}, {timeout:260000});
    if(action!=='inspect'){lastFingerprint='';void pollNow()}
    const reply=result.structuredContent as any;
    if (result.isError) throw Error(reply?.error||'');
    return reply;
  }, app && !demoMode && !isWebMode && allHistory && !state.new_chat_defaults
    ? {target:currentScopeOwner(), select:switchToInspection} : undefined,
    isWebMode && !demoMode ? {resolve:resolveScheduleTarget,send:sendSchedule} : undefined);
  const hideAccess = !app || state.write_sandbox !== 'full-access';
  const fullAccess = document.getElementById('full-access-note');
  if (fullAccess) fullAccess.hidden = hideAccess;
  const menuAccess = document.getElementById('menu-access-note');
  if (menuAccess) menuAccess.hidden = hideAccess;
  const dialog = document.getElementById('first-choice') as HTMLDialogElement;
  const reopen = document.getElementById('reopen-choice') as HTMLButtonElement;
  const waiting = !!pending && bound;
  const sendingTo = pending && confirmingDispatches.get(pending.dispatch_id);
  const verifying = !!pending && choiceChecks.has(pending.dispatch_id);
  const pref = state.dsh_inspection?.preferences;
  const effectiveReceipt = pref?.next_policy || pref?.policy || state.global_defaults?.dsh_receipt || 'normal';
  const silent = effectiveReceipt === 'silent';
  const normalLabel = language==='en' ? 'Normal' : '正常通知';
  const silentLabel = language==='en' ? 'Silent' : '静默完成';
  const showReceipt = inspectOwner && showRoute && route==='dsh' && state.global_defaults?.dsh_receipt;
  syncFollowup?.(followup, inspectOwner, showReceipt ? effectiveReceipt : undefined);
  if (!pending || pendingReceipt?.owner !== owner || pendingReceipt?.id !== pending.dispatch_id) pendingReceipt=undefined;
  const picker = document.getElementById('pending-receipt-value') as HTMLSelectElement | null;
  if (picker) {
    const visible = !!(waiting && inspectOwner && !requested && available.includes('dsh') && state.global_defaults?.dsh_receipt);
    document.getElementById('pending-receipt')!.hidden = !visible;
    const timer = pending?.followup_mode==='timer';
    const needsEvents = timer && pref?.next_policy==='silent';
    picker.options[0].textContent = tr('沿用当前设置（{0}）', silent && (!timer || needsEvents) ? silentLabel : normalLabel);
    picker.querySelector<HTMLOptionElement>('option[value=silent]')!.disabled = timer;
    picker.value = pending?.receipt_policy || pendingReceipt?.value || '';
    picker.disabled = !visible || choiceBusy || !!sendingTo || verifying || !!pending?.receipt_policy;
    picker.onchange = () => {
      if (owner && pending) pendingReceipt = {owner,id:pending.dispatch_id,value:picker.value};
      render();
    };
    syncSelects(picker.parentElement!);
    const hint = document.getElementById('pending-receipt-hint')!;
    hint.hidden = !visible || !(pref?.next_policy && picker.value || pending?.receipt_policy || timer && silent);
    hint.textContent = timer && silent && !picker.value ? (needsEvents ?
      (language==='en'?'Silent needs App events. Choose Normal for this task to continue.':'静默完成需要应用内事件通知。请为这笔任务选择「正常通知」后继续。') :
      (language==='en'?'Timer follow-up keeps normal delivery.':'定时检查仍按正常方式跟进。')) : pref?.next_policy ?
      (language==='en'?'This choice overrides and consumes the next DSH setting.':'这次选择会覆盖「下一单」的回执设置，派单后该设置会自动清除。') :
      (language==='en'?'Receipt specified by this dispatch.':'派单已指定回执方式。');
  }
  (document.getElementById('cancel-pending') as HTMLButtonElement).disabled = !waiting || choiceBusy || !!sendingTo || verifying;
  if (!pending) deferredDispatch = '';
  const show = waiting && !sendingTo && !verifying && deferredDispatch !== pending!.dispatch_id;
  reopen.hidden = !waiting || show || !!sendingTo || verifying;
  document.getElementById('choice-summary')!.textContent = pending?.prompt || '';
  const choiceFollowup = document.getElementById('choice-followup');
  if (choiceFollowup) choiceFollowup.textContent = pending?.followup_mode ? tr("本次跟进方式：{0}", followupLabel(pending.followup_mode)) : '';
  const workspaceHint = document.getElementById('choice-worktree');
  if (workspaceHint) {
    workspaceHint.hidden = pending?.mode !== 'write';
    const exception = document.getElementById('workspace-exception') as HTMLInputElement;
    const scope = [owner,pending?.dispatch_id].join('/');
    if (exception.dataset.scope !== scope || !pending?.workspace_confirmation) exception.checked = false;
    exception.dataset.scope = scope;
    exception.parentElement!.hidden = !pending?.workspace_confirmation;
    exception.disabled = !!sendingTo || choiceBusy || verifying;
    exception.nextElementSibling!.textContent = language==='en' ? 'Write in place for this task only' : '仅本单改为原地编辑';
    const requestedMode = state.workspace_mode==='worktree' && pending?.requested_workspace_mode==='auto'
        ? 'worktree' : pending?.requested_workspace_mode || state.workspace_mode;
    workspaceHint.textContent = pending?.workspace_confirmation ? ((language==='en'
        ? 'This chat uses a worktree. Writing in place requires local confirmation. '
        : '本对话使用工作副本。改为原地编辑需在本机确认。')+(pending.cwd||''))
      : requestedMode === 'in-place' ? tr("此对话会直接修改 Git 项目中的文件。")
      : requestedMode === 'auto' ? tr("智能决定会在项目空闲时原地编辑，并发写入时使用 Worktree。")
      : tr("Git 写任务默认使用隔离的工作副本。");
  }
  document.querySelectorAll<HTMLButtonElement>('[data-route-pick], [data-pick]').forEach((btn) => {
    const key = (btn.dataset.pick || btn.dataset.routePick) as Executor;
    const info = state.executors?.[key];
    btn.disabled = !bound || choiceBusy || !!(btn.dataset.pick && (sendingTo || verifying))
      || info?.available === false || !!(btn.dataset.pick === 'dsh' && (requested ||
          (pending?.followup_mode==='timer' && pref?.next_policy==='silent' && picker && !picker.value)));
    if (btn.dataset.routePick) {
      btn.setAttribute('aria-pressed', String(route === key));
      btn.dataset.unavailable = String(info?.available === false);
    }
    const destination = btn.dataset.routePick ? tr("本对话后续新任务派给 {0}，正在执行的任务和续派不变。", executorLabel(key)) : executorLabel(key);
    btn.title = info?.available === false ? info.reason || tr("不可用") : destination;
    if (btn.dataset.routePick) btn.setAttribute('aria-label', destination);
  });
  const missing = bound && state.executors ? Object.values(state.executors).filter(e => !e.available) : [];
  const reason = missing.length === 2 ? missing.map(e => e.reason).filter(Boolean).join(' ') : '';
  const detect = document.getElementById('menu-detect');
  if (detect) detect.hidden = !bound || demoMode;
  const accessEntry = document.getElementById('access-entry');
  if (accessEntry) {
    accessEntry.hidden = demoMode;
    const label = accessEntry.querySelector('span');
    if (label) label.textContent = language === 'en' ? 'Session access' : '会话查询权限';
  }
  const nativeEntry = document.getElementById('native-entry');
  if (nativeEntry) {
    nativeEntry.hidden = demoMode || !hostConversation && !chatsForPanel().length;
    nativeEntry.querySelector('span')!.textContent = language==='en' ? 'Resume a native session' : '续接原生会话';
  }
  const exportChat = document.getElementById('menu-export-all');
  if (exportChat) exportChat.hidden = !bound || demoMode || !state.conversation_id;
  const progress = sendingTo ? tr("正在派给 {0}…", executorLabel(sendingTo)) : verifying ? tr("正在确认待派任务…") : choiceBusy ? tr("正在保存…") : choiceError;
  const message = [progress, reason].filter(Boolean).join(' ');
  document.getElementById('choice-notice')!.textContent = message;
  const routeNotice = document.getElementById('route-notice')!;
  routeNotice.hidden = show || !message;
  document.getElementById('route-message')!.textContent = message;
  document.querySelectorAll<HTMLButtonElement>('[data-retry]').forEach((btn) => { btn.hidden = !reason; });
  const releaseDialog = document.getElementById('release-dialog') as HTMLDialogElement | null;
  if (show && !dialog.open && !releaseDialog?.open) {
    dialog.showModal();
  } else if (!show && dialog.open) {
    dialog.close();
    const focusTarget = sendingTo || verifying ? routeNotice : waiting ? reopen : control.querySelector<HTMLButtonElement>('[aria-pressed="true"]');
    focusTarget?.focus({ preventScroll: true });
  }
  const mixed = document.getElementById('mixed-route')!;
  mixed.hidden = !route || !executor || route === executor;
  mixed.textContent = mixed.hidden ? '' : multitask ? tr("正在查看 {0} 的任务，下次派发给 {1}", executorLabel(executor), executorLabel(route)) : tr("{1}，下一笔任务将发给 {0}", executorLabel(route), status === 'running'
    ? tr("当前由 {0} 执行", executorLabel(executor)) : tr("正在查看 {0} 历史任务", executorLabel(executor)));
}

async function confirmDispatch(executor: Executor): Promise<void> {
  const pending = state.pending_choice;
  const conversation = state.conversation_id;
  if (!app || choiceBusy || !pending || !conversation) return;
  const id = pending.dispatch_id;
  if (confirmingDispatches.has(id) || dispatchedChoices.has(id) || choiceChecks.has(id)) return;
  const speed = executor === 'codex' ? {codex_speed: choiceFastEnabled(pending) ? 'fast' : 'standard'} : {};
  const preference = choiceSpeedDraft?.dispatchId === id ? {conversation_speed: choiceSpeedDraft.fast ? 'fast' : 'standard'} : {};
  confirmingDispatches.set(id, executor);
  if (!hostConversation) viewedConversation = conversation;
  pinnedTarget = {dispatchId:id};
  pinResolved = false;
  stateEpoch++;
  choiceError = '';
  render();
  try {
    const response = await app.callServerTool({name:'confirm_monitor_dispatch', arguments:{
      dispatch_id:id, executor, conversation_id:conversation, ...speed, ...preference,
      ...(pending.workspace_confirmation ? {workspace_choice:
        (document.getElementById('workspace-exception') as HTMLInputElement).checked ? 'in-place' : 'worktree'} : {}),
      ...(executor==='dsh' && !pending.receipt_policy && pendingReceipt?.owner===conversation &&
          pendingReceipt.id===id && pendingReceipt.value ? {dsh_receipt:pendingReceipt.value} : {}),
      ...(conversation === hostConversation && hostCatalogCwd ? {cwd:hostCatalogCwd} : {}),
    }}, {timeout:260000});
    const data = response.structuredContent;
    if (response.isError || !isDashboardState(data) || data.conversation_id !== conversation
        || data.focus_dispatch_id !== id || data.pending_choice?.dispatch_id === id) {
      throw Error(String((data as {error?: string} | undefined)?.error || tr("未收到派单回执，请重试")));
    }
    // A poll can already have shown this task (and the user may have moved on).
    if (dispatchedChoices.has(id)) return;
    dispatchedChoices.add(id);
    if (state.conversation_id !== conversation) return;
    stateEpoch++;
    if (data.pending_choice) deferredDispatch = data.pending_choice.dispatch_id;
    applyIncoming(pinnedTarget?.dispatchId === id ? data : {...data, focus_dispatch_id:undefined, focus_session_id:undefined});
  } catch (error) {
    if (dispatchedChoices.has(id)) return;
    // Keep the choice locked across reconnects until a fresh ledger snapshot arrives.
    choiceChecks.set(id, {conversation, focusOnStart:false, error:error instanceof Error ? error.message : String(error)});
    if (state.conversation_id !== conversation) return;
    stateEpoch++;
    void pollNow();
  } finally {
    confirmingDispatches.delete(id);
    if (state.conversation_id === conversation) render();
  }
}

let endfieldIntroPlayed = false;
let endfieldIntroTimer = 0;
let endfieldWipeTimer = 0;

function prefersReducedMotion(): boolean {
  return !!window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
}

function wireEndfieldSidebarToggle(): void {
  const btn = document.getElementById('ef-side-toggle') as HTMLButtonElement | null;
  if (!btn) return;
  const key = 'ef-side-collapsed';
  const apply = (collapsed: boolean) => {
    document.documentElement.classList.toggle('ef-side-collapsed', collapsed);
    btn.setAttribute('aria-pressed', collapsed ? 'true' : 'false');
  };
  let initial = false;
  try {
    initial = localStorage.getItem(key) === '1';
  } catch { /* ignore storage errors */ }
  apply(initial);
  btn.addEventListener('click', () => {
    const next = !document.documentElement.classList.contains('ef-side-collapsed');
    apply(next);
    try {
      localStorage.setItem(key, next ? '1' : '0');
    } catch { /* ignore storage errors */ }
  });
}

function playEndfieldIntro(): void {
  if (endfieldIntroPlayed || typeof window.matchMedia !== 'function' || prefersReducedMotion()) return;
  endfieldIntroPlayed = true;
  const root = document.documentElement;
  if (!root?.classList) return;
  root.classList.add('ef-booting');
  window.clearTimeout(endfieldIntroTimer);
  endfieldIntroTimer = window.setTimeout(() => {
    root.classList.remove('ef-booting');
  }, 760);
  const mq = window.matchMedia?.('(prefers-reduced-motion: reduce)');
  mq?.addEventListener?.('change', () => {
    if (mq.matches) {
      window.clearTimeout(endfieldIntroTimer);
      root.classList.remove('ef-booting');
    }
  });
}

function triggerEndfieldWipe(): void {
  if (prefersReducedMotion()) return;
  const bar = document.getElementById('ef-edge-wipe');
  if (!bar) return;
  bar.classList.remove('is-wiping');
  void bar.offsetWidth;
  bar.classList.add('is-wiping');
  window.clearTimeout(endfieldWipeTimer);
  endfieldWipeTimer = window.setTimeout(() => {
    bar.classList.remove('is-wiping');
  }, 320);
}

async function submitSetting(name: string, args: Record<string, unknown>, saved?: (result: DashboardState) => void): Promise<boolean> {
  const prevExecutor = name === 'set_monitor_executor' ? state.route_executor : undefined;
  if (demoMode) {
    switch (name) {
      case 'set_monitor_executor':
        state.route_executor = args.executor as Executor;
        if (args.executor !== prevExecutor) triggerEndfieldWipe();
        break;
      case 'save_workspace_mode':
        state.workspace_mode = args.workspace_mode as WorkspaceMode;
        break;
      case 'set_codex_dispatch_speed':
        state.next_codex_speed = args.speed as CodexSpeed;
        break;
      default:
        return false;
    }
    render();
    return true;
  }
  const defaults = name === 'save_new_chat_models' || name === 'save_global_defaults';
  if (!app || choiceBusy || (!defaults && !state.conversation_id)) return false;
  const conversation = state.conversation_id;
  const epoch = ++stateEpoch;
  const request = ++settingRequest;
  const modelSetting = defaults || name === 'save_codex_model_settings' || name === 'save_dsh_model_settings' || name === 'save_workspace_mode';
  if (name === 'set_monitor_executor') switchingRoute = {conversation, executor: args.executor as Executor};
  if (modelSetting) modelError = '';
  choiceBusy = true;
  choiceError = '';
  render();
  try {
    const callArgs = { ...args, ...(conversation ? {conversation_id: conversation} : {}),
      ...(conversation && conversation === hostConversation && hostCatalogCwd ? {cwd: hostCatalogCwd} : {}) };
    const res = await app.callServerTool({ name, arguments: callArgs },args.dsh_receipt || args.external!==undefined?{timeout:260000}:undefined);
    if (request !== settingRequest || conversation !== state.conversation_id) return false;
    const result = res.structuredContent;
    const data = defaults && !conversation && result && typeof result === 'object'
      && 'new_chat_defaults' in result && result.new_chat_defaults === true
      ? {...state, ...result} : result;
    if (res.isError || !isDashboardState(data) || (name === 'save_workspace_mode'
        && (data.conversation_id !== conversation || data.workspace_mode !== args.workspace_mode
          || (args.parallel_writes !== undefined && data.workspace_location?.parallel_writes !== args.parallel_writes)))) {
      throw new Error(String((res.structuredContent as {error?: string} | undefined)?.error || (res.content as any[])?.find(c=>c.type==="text")?.text || tr("保存失败，请重试")));
    }
    if (epoch === stateEpoch) applyIncoming(data);
    if (name === 'set_monitor_executor' && args.executor !== prevExecutor) triggerEndfieldWipe();
    saved?.(data);
    return true;
  } catch (error) {
    if (epoch === stateEpoch || modelSetting && request === settingRequest && conversation === state.conversation_id) {
      const message = error instanceof Error ? error.message : tr("保存失败，请重试");
      if (modelSetting) modelError = message;
      else choiceError = message;
    }
    return false;
  } finally {
    if (request === settingRequest) {
      switchingRoute = undefined;
      choiceBusy = false;
      if (epoch !== stateEpoch) lastFingerprint = '';
      render();
    }
  }
}

function liveTimer(start: number): string {
  return `<span class="live-timer" data-start="${esc(start)}"></span>`;
}

function updateLiveTimers(): void {
  document.querySelectorAll<HTMLElement>('.live-timer').forEach(el => {
    const value = fmtDur((displayTime() - Number(el.dataset.start)) / 1000);
    if (el.textContent !== value) el.textContent = value;
  });
}

const taskStatuses = new Map([
  ['running', ['st-running', '运行中']], ['completed', ['st-done', '已完成']],
  ['failed', ['st-err', '已失败']], ['aborted', ['st-abort', '已中止']], ['unverified', ['st-muted', '状态待核实']],
]);
const cardContents = new WeakMap<HTMLElement, string>();

function questionKey(address: QuestionAddress): string {
  return JSON.stringify([address.conversation_id, address.dispatch_id, address.question_id]);
}

function waitingBadge(session: Session): string {
  const turn = session.turns.find(t => t.pending_questions?.length);
  return turn ? `<span class="question-badge">${tr("{0} 等你回复", executorLabel(turn.executor || session.executor))}</span>` : '';
}

function renderQuestionNotices(): void {
  const bar = document.getElementById('question-notices');
  if (!bar) return;
  const notices = state.pending_questions || [];
  const html = notices.map(n => `<button type="button" data-sid="${esc(n.session_id)}" data-target-question="${esc(questionKey(n))}">
    <strong>${tr("{0} 等你回复", executorLabel(n.executor))}</strong>${tr('：')}${esc(n.task_title)}<small>${esc(n.source === "codex_approval" && n.header ? tr(n.header) : n.header || n.question)}</small></button>`).join('');
  if (html !== noticeHtml) bar.innerHTML = noticeHtml = html;
  bar.hidden = !notices.length;
}
let noticeHtml = '';
let targetQuestion: string | undefined;

function revealQuestion(): void {
  if (!targetQuestion) return;
  const form = document.querySelector<HTMLFormElement>(`form[data-question="${CSS.escape(targetQuestion)}"]`);
  if (!form) return;
  if (!form.contains(document.activeElement)) form.focus({preventScroll:true});
  form.scrollIntoView({behavior:'instant', block:'center'});
  targetQuestion = undefined;
}

function canContinue(turn?: Turn): boolean {
  return turn?.can_continue === true && ['completed', 'aborted', 'failed'].includes(turn.status) && !turn.pending_questions?.length;
}

function goalResumeBusy(turn: Turn | undefined, text: string): boolean {
  return !!turn?.dsh_external_running && text.trim() === '/goal resume';
}

function questionDraft(address: QuestionAddress): QuestionDraft {
  const key = questionKey(address);
  let draft = questionDrafts.get(key);
  if (!draft) {
    const {conversation_id, dispatch_id, question_id} = address;
    draft = {address:{conversation_id, dispatch_id, question_id}, answers: [], replyId: '', sending: false, error: ''};
    questionDrafts.set(key, draft);
  }
  return draft;
}

function isDelivered(receipt?: QuestionReceipt): boolean {
  return receipt?.delivery_state === 'delivered';
}

function answerValues(answer?: Answer): string[] {
  const typed = answer?.text.trim();
  return [...(answer?.selected || []), ...(typed ? [typed] : [])];
}

function approvalQuestion(question: string, labelLines: number[] = []): string {
  return question.split('\n').map((line, index) => {
    if (!index) return tr(line);
    const separator = line.indexOf('：');
    if (!labelLines.includes(index) || separator < 0 || language !== 'en') return line;
    const label = line.slice(0, separator);
    return tr(label) === label ? line : tr(label) + ': ' + line.slice(separator + 1);
  }).join('\n');
}

function questionTitle(item: QuestionItem): string {
  return item.question || item.title || item.header || tr("问题");
}

function recordReceipt(receipt: QuestionReceipt): void {
  const draft = questionDraft(receipt);
  const previous = draft.receipt;
  // Older services send status-only receipts. Only reuse values for the same submission.
  if (!receipt.answer_items && draft.replyId === receipt.reply_id && draft.question) {
    receipt = {...receipt, answer_items:draft.question.questions.map((item, i) => ({
      question:questionTitle(item), values:answerValues(draft.answers[i]),
    })).filter(item => item.values.length)};
  }
  if (previous?.reply_id === receipt.reply_id) {
    if (previous.answer_items && (!receipt.answer_items || receipt.answer_items_truncated && !previous.answer_items_truncated)) {
      receipt = {...receipt, answer_items:previous.answer_items, answer_items_truncated:previous.answer_items_truncated};
    } else if (receipt.answer_items && (!previous.answer_items || previous.answer_items_truncated && !receipt.answer_items_truncated)) {
      // A focused snapshot can fill in a compacted receipt without changing its delivery state.
      previous.answer_items = receipt.answer_items;
      previous.answer_items_truncated = receipt.answer_items_truncated;
    }
  }
  if (previous && ((previous.updated_ms || 0) > (receipt.updated_ms || 0) ||
      previous.reply_id === receipt.reply_id && (isDelivered(previous) ||
      previous.delivery_state === 'failed' && receipt.delivery_state !== 'failed'))) return;
  draft.receipt = receipt;
  if (draft.replyId === receipt.reply_id) draft.error = '';
  if (isDelivered(receipt) || receipt.delivery_state === 'continued') {
    if (draft.replyId === receipt.reply_id && receipt.child_dispatch_id &&
        (!hostConversation || hostConversation === receipt.conversation_id)) {
      pinnedTarget = {dispatchId:receipt.child_dispatch_id};
      pinResolved = false;
      runningAtPinRelease = null;
    }
    draft.answers = [];
    draft.replyId = '';
    draft.error = '';
  }
}

function submittedQuestionCard(receipt: QuestionReceipt): string {
  const rows = (receipt.answer_items || []).map(item => `<div class="question-reply-item">
    <dt>${esc(item.question)}</dt>
    ${item.values.map(value => `<dd class="question-reply-value">${esc(value)}</dd>`).join('')}
  </div>`).join('');
  const failed = receipt.delivery_state === 'failed';
  const status = isDelivered(receipt) ? tr("已送达") : failed ? tr("送达失败") : receipt.delivery_state === 'continued' ? tr("已创建续跑，等待执行器接收…") : tr("已提交，等待执行器确认送达…");
  const author = receipt.origin === 'delegate' ? (language==='en'?'Answered by Antigravity':'反重力代答') : receipt.origin === 'agent' ? tr("原对话的回复") : tr("我的回复");
  return `<section class="question-card question-reply" data-question="${esc(questionKey(receipt))}" aria-label="${author}">
    <div class="question-reply-heading"><strong>${author}</strong><small role="status">${status}</small></div>
    ${rows ? `<dl>${rows}</dl>` : ''}
    ${receipt.answer_items_truncated ? `<p class="question-reply-note">${tr("仅显示部分回复内容")}</p>` : ''}
    ${failed && receipt.error_message ? `<p role="alert">${esc(receipt.error_message)}</p>` : ''}
  </section>`;
}

function questionCards(turn: Turn, owned: boolean): string {
  for (const question of turn.pending_questions || []) {
    const address = {conversation_id:turn.conversation_id!, dispatch_id:turn.dispatch_id!, question_id:question.question_id};
    const draft = questionDraft(address);
    const full = question.detail_revision && expandedTurnTexts.get(questionTextKey(turn, question))?.text;
    draft.question = full ? {...question, questions: JSON.parse(full), detail_revision:undefined} : question;
  }
  const cards: string[] = [];
  for (const [key, draft] of questionDrafts) {
    if (draft.address.conversation_id !== turn.conversation_id || draft.address.dispatch_id !== turn.dispatch_id) continue;
    const q = draft.question;
    const open = turn.pending_questions?.some(p => p.question_id === draft.address.question_id);
    if (!open && !draft.receipt && !draft.error && !draft.sending && !draft.answers.length) continue;
    if (draft.receipt && (draft.receipt.delivery_state !== 'failed' || !open)) {
      cards.push(submittedQuestionCard(draft.receipt));
      continue;
    }
    if (q?.detail_revision && open) {
      const saved = expandedTurnTexts.get(questionTextKey(turn, q));
      const label = saved?.loading ? tr("正在加载完整问题…") : saved?.error ? tr("加载失败，点击重试") : tr("查看完整问题并回复");
      cards.push('<section class="question-card"><p>' + esc(questionTitle(q.questions[0])) +
        '</p><button type="button" class="older-events" data-text-field="question:' + esc(q.question_id) +
        '" data-turn="' + esc(turn.turn_id) + '"' + (saved?.loading ? ' disabled' : '') + '>' + label + '</button></section>');
      continue;
    }
    const questions = (q?.questions || []).map((item, i) => {
      const approval = q?.kind === 'approval';
      const title = approval ? approvalQuestion(questionTitle(item), item.approval_label_lines) : questionTitle(item);
      const options = (item.options || []).map((option, j) => `<button type="button" class="question-option"
        data-choice="${j}" aria-pressed="false"><strong>${esc(approval ? tr(option.label) : option.label)}</strong>${option.description ? `<small>${esc(option.description)}</small>` : ''}</button>`).join('');
      return `<fieldset data-item="${i}"><legend>${item.header && item.header !== title ? `<small>${esc(approval ? tr(item.header) : item.header)}</small>` : ''}${esc(title)}</legend>
        <div class="question-options">${options}</div>
        <textarea rows="2" data-editor="${esc(key)}:${i}" aria-label="${tr("{0}，自由输入", esc(title))}" placeholder="${q?.kind === 'approval' ? tr("可输入上方审批选项…") : tr("自由输入…")}"></textarea></fieldset>`;
    }).join('');
    const native=q?.kind==='approval'&&q.source==='dsh_question'?q.native:null;
    const by=native?.delegated_until&&native.delegated_until>Date.now()?'Antigravity':language==='en'?'You':'本人';
    cards.push(`<form class="reply-compose question-card" ${native?'data-native-approval':''} tabindex="-1" data-question="${esc(key)}"
      data-open="${!!open && owned}">
      ${q?.answer_until&&q.answer_until>Date.now()?`<small class="question-route">${language==='en'?'Antigravity may answer. You can still reply.':'已委托反重力代答，你仍可直接回复。'}</small>`:''}
      ${native?`<small data-countdown="${Number(native.expires)}">${language==='en'?'Reviewer: ':'审批人：'}${by}${language==='en'?', sandbox: ':'，沙箱：'}${esc(native.sandbox)}${language==='en'?', policy: ':'，审批策略：'}${esc(native.policy)}${language==='en'?', ':'，'}<span></span></small>`:''}${questions}
      ${open && q?.reply_route === 'continue_session' ? `<small class="question-route">${tr("本轮已结束，回复将在原会话继续。")}</small>` : ''}
      <div class="reply-actions"><small class="notification">${open ? (q?.notification_state === 'notified' ? tr("已提醒原对话") : tr("面板已提醒，等待原对话同步")) : ''}</small>
        <button type="submit">${tr("回复本次提问")}</button></div>
      <p role="alert" hidden></p></form>`);
  }
  const omitted = turn.omitted_question_replies || 0;
  return (omitted ? `<p class="question-reply-note">${tr("另有 {0} 条较早的回复", esc(omitted))}</p>` : '') + cards.join('');
}

function refreshApprovalClocks(){
  for(const node of document.querySelectorAll<HTMLElement>('[data-countdown]')){
    const seconds=Math.max(0,Math.ceil((Number(node.dataset.countdown)-Date.now())/1000));
    node.querySelector('span')!.textContent=language==='en'?seconds+' s left':'剩余 '+seconds+' 秒';
    if(!seconds)node.closest('form')?.querySelectorAll<HTMLButtonElement>('button').forEach(b=>b.disabled=true);
  }
}

function syncQuestion(form: HTMLFormElement): void {
  const draft = questionDrafts.get(form.dataset.question!)!;
  const receipt = draft.receipt;
  const closed = form.dataset.open !== 'true';
  const locked = closed || draft.sending;
  form.querySelectorAll<HTMLFieldSetElement>('fieldset').forEach((field, i) => {
    const answer = draft.answers[i];
    field.disabled = locked;
    field.querySelectorAll<HTMLButtonElement>('[data-choice]').forEach((option, j) => {
      const label = draft.question!.questions[i].options![j].label;
      option.setAttribute('aria-pressed', String(!!answer?.selected.includes(label)));
    });
    const input = field.querySelector('textarea');
    if (input && input.value !== (answer?.text || '')) input.value = answer?.text || '';
  });
  const submit = form.querySelector<HTMLButtonElement>('[type=submit]')!;
  submit.textContent = draft.sending ? tr("发送中…") : tr("回复本次提问");
  submit.disabled = locked || !draft.answers.some(a => a.selected.length || a.text.trim());
  const error = form.querySelector<HTMLElement>('[role=alert]')!;
  error.textContent = draft.error || receipt?.error_message || (receipt?.delivery_state === 'failed' ? tr("回答送达失败") :
    closed && !draft.sending ? tr("此问题已关闭或不属于当前对话") : '');
  error.hidden = !error.textContent;
}

function hasDeck(rows:Session[]) {
  return (state.deck_total ?? rows.length) > 1 && rows.length > 0;
}

function pager(deck: boolean): string {
  if (!state.supports_session_detail) return '';
  const index = (deck ? state.deck_page : state.history_page) || 0;
  const size = deck || !allHistory ? 50 : 15;
  const total = deck ? state.deck_total : state.history_total;
  const hasNext = deck ? state.deck_more : state.history_more ?? ((state.history_keys?.length ?? state.sessions?.length ?? 0) >= size);
  const address = deck ? ' data-deck="1"' : '';
  const button = (page:number, label:string, action='') =>
    `<button type="button" class="history-more" data-page="${page}"${address} data-action="${action}">${label}</button>`;
  const parts: string[] = [];
  if (!deck && total != null) parts.push(searchQuery ? tr("匹配 {0} 笔", total) :
    allHistory ? tr("历史共 {0} 笔", total) : tr("共 {0} 笔", total));
  if (hasNext || index) {
    if (index) parts.push(button(index-1, tr("上一页")));
    parts.push(total == null ? String(index + 1) : tr("第 {0}/{1} 页", index+1, Math.max(1, Math.ceil(total/size))));
    if (hasNext) parts.push(button(index+1, tr("下一页")));
  }
  const selected = deck ? state.selected_page : state.selected_history_page;
  if (selected != null && selected !== index && JSON.stringify(state.selected_key) === selectedKey)
    parts.push(button(selected, tr("定位当前任务（第 {0} 页）", selected+1)));
  if (deck && state.running_target) parts.push(button(state.running_target.page,
    tr("另有 {0} 笔运行中",state.running_target.count),'running'));
  if (state.list_updated) parts.push(button(0,tr("任务列表有更新，查看最新"),'latest'));
  if (pageFailed) parts.push(button(index,tr("加载失败，点击重试"),'retry'));
  return parts.length ? `<div class="history-pager">${parts.join('')}</div>` : '';
}

function changePage(button: HTMLButtonElement) {
  const target = Number(button.dataset.page);
  const action = button.dataset.action;
  const deck = !!button.dataset.deck;
  if (action === 'running' && state.running_target) {
    const key = state.running_target.key;
    selectedKey = inspectedSession = JSON.stringify(key);
    selectedSid = key[2];
    pinnedTarget = null;
    listRevision = '';
  }
  if (action === 'latest') {
    listRevision = '';
    historyPage = deckPage = 0;
  } else if (action !== 'retry') {
    if (sharedPages()) historyPage = deckPage = target;
    else if (deck) deckPage = target;
    else historyPage = target;
  }
  stateEpoch++;
  lastFingerprint = '';
  const area = button.closest<HTMLElement>('#task-options,#side-list,#deck-pages');
  void pollNow(() => {
    const list = document.getElementById('multi-deck-list');
    if (list && (deck || sharedPages())) list.scrollTop = 0;
    if (area && !deck) area.scrollTop = 0;
    if (document.activeElement === document.body) area?.querySelector<HTMLElement>('.history-more')?.focus({preventScroll:true});
  });
}

function renderMultiTaskDeck(cohort: Session[], retainedMeters: Set<string>, now: number): void {
  const active = hasDeck(cohort);
  document.getElementById('chat-pane')?.classList.toggle('is-multitask', active);
  const deck = document.getElementById('multi-task-deck');
  const list = document.getElementById('multi-deck-list');
  if (!active) deckExpanded = false;
  if (deck) {
    deck.hidden = !active;
    deck.classList.toggle('is-deck-expanded', deckExpanded);
  }
  const expand = document.getElementById('mt-expand-btn');
  if (expand) {
    expand.hidden = !active;
    expand.setAttribute('aria-expanded', String(deckExpanded));
    expand.textContent = deckExpanded ? tr("收起") : tr("展开本页");
  }
  if (!list) return;
  if (!active) {
    if (list.childElementCount) list.replaceChildren();
    return;
  }
  const summary = document.getElementById('multi-deck-summary');
  const counts = [...taskStatuses].flatMap(([status, [,label]]) => {
    const count = state.deck_status_counts?.[status] ?? cohort.filter(s => s.status === status).length;
    return count ? [count + ' ' + tr(label)] : [];
  });
  if (state.deck_total != null) counts.unshift(tr("共 {0} 笔", state.deck_total));
  else counts.unshift(tr("已加载 {0} 笔", cohort.length));
  if (summary) summary.title = summary.textContent = counts.join(tr('，'));
  const controls = document.getElementById('deck-pages');
  if (controls) {
    const html = pager(true);
    if (html !== controls.dataset.markup) {
      controls.innerHTML = html;
      controls.dataset.markup = html;
    }
    controls.hidden = !html;
  }
  const peers = new Map<Executor, string[]>();
  for (const row of cohort) {
    const executor = taskExecutor(row);
    if (!peers.has(executor)) peers.set(executor, []);
    peers.get(executor)!.push(cardId(row));
  }
  const existing = new Map([...list.children].map(el => [(el as HTMLElement).dataset.row, el as HTMLButtonElement]));
  const featured = cohort.find(s=>s.status==='running' && rowKey(s)===selectedKey)
    || cohort.find(s=>s.status==='running') || cohort[0];
  cohort.forEach((s, index) => {
    const executor = taskExecutor(s);
    const ids = peers.get(executor)!;
    const id = cardId(s);
    let width = id.length <= 8 ? id.length : 4;
    while (width < id.length && ids.some(other => other !== id && other.slice(-width) === id.slice(-width))) width++;
    const chip = ids.length > 1 ? `<span class="mt-disambig" title="${esc(id)}">#${esc(id.slice(-width))}</span>` : '';
    const t = s.turns.at(-1);
    const [statusClass, label] = taskStatuses.get(s.status) || taskStatuses.get('unverified')!;
    const selected = rowKey(s) === selectedKey;
    const activity = latestTaskActivity(s);
    let status = tr(label);
    let progress = '';
    if (s.status === 'running') {
      status = `<span class="mt-dot"></span>${tr("运行中")}` + (t?.started_ms != null ? ' ' + liveTimer(t.started_ms) : '');
      const key = runningKey(s);
      const meter = observeRunningTurn(key, t, executor, state.sessions || [], now);
      retainedMeters.add(key);
      progress = '<span class="mt-progress">' + turnProgressRail(executor, key, meter) + '</span>';
    } else if (s.status === 'completed') status = (tr("✓ 已完成 ") + fmtDur(t?.duration_s)).trim();
    else if (s.status === 'failed') status = tr("✕ 执行失败");
    else if (s.status === 'aborted') status = tr("■ 已中止");
    const title = esc(taskTitle(s));
    const html = `<span class="mt-card-top"><span class="mt-exec">${executor === 'dsh' ? MINI_DSH_SVG : MINI_OPENAI_SVG}${executorLabel(executor)}</span>${chip}<span class="mt-title" title="${title}">${title}</span>${waitingBadge(s) || `<span class="mt-status ${statusClass}">${status}</span>`}</span>
      <span class="mt-card-bottom"><span class="mt-activity${activity.waiting ? ' is-waiting' : ''}" title="${esc(activity.text)}">${esc(activity.text)}</span><span class="mt-view-tag">${selected ? tr("正在查看") : tr("查看日志")}</span></span>${progress}`;
    const previousKey = existing.has(rowKey(s)) ? rowKey(s) : s.dispatch_ids?.map(id => rowKey(s,id)).find(id => existing.has(id));
    const card = existing.get(previousKey) || document.createElement('button');
    existing.delete(previousKey);
    card.type = 'button';
    card.className = 'mt-card' + (selected ? ' is-selected' : '') + (s===featured?' featured':'');
    card.dataset.sid = s.session_id;
    card.dataset.row = rowKey(s);
    card.dataset.executor = executor;
    card.dataset.status = s.status;
    card.setAttribute('aria-pressed', String(selected));
    if (cardContents.get(card) !== html) {
      card.innerHTML = html;
      cardContents.set(card, html);
    }
    if (list.children[index] !== card) list.insertBefore(card, list.children[index] || null);
  });
  existing.forEach(card => card.remove());
}

function innerScrollers(feed: HTMLElement): Map<string, HTMLElement> {
  const nodes = new Map<string, HTMLElement>();
  for (const el of feed.querySelectorAll<HTMLElement>('.step-out, .diff-view, .prompt-full')) {
    if (el.closest('details:not([open])')) continue;
    const key = el.closest<HTMLElement>('details[data-key]')?.dataset.key;
    if (key) nodes.set(scrollKey(el, key), el);
  }
  return nodes;
}

const expandedTurnTexts = new Map<string, {text?: string; loading?: boolean; error?: boolean}>();

const openPrompts = new Map<string,number>();
function restorePromptButton(turn:Turn, top?:number) {
  const button = [...document.querySelectorAll<HTMLButtonElement>('.more-prompt')]
    .find(b => b.dataset.turn === turn.turn_id && b.dataset.dispatch === (turn.dispatch_id || ''));
  const scroller = document.getElementById('chat-scroll');
  if (scroller && top != null) scroller.scrollTop = top;
  button?.focus({preventScroll:true});
}

function turnTextKey(sessionId: string, turn: Turn, field: TextField): string {
  return JSON.stringify([sessionId, turn.turn_id, turn.dispatch_id, field, turn[`${field}_revision`] ?? (field === 'prompt' ? turn.prompt : undefined)]);
}

function turnText(sessionId: string, turn: Turn, field: TextField) {
  const revision = turn[`${field}_revision`];
  if (!revision) return {text:turn[field], button:''};
  const key = turnTextKey(sessionId, turn, field);
  const saved = expandedTurnTexts.get(key);
  if (saved?.text !== undefined) return {text:saved.text, button:''};
  const name = field === 'prompt' ? tr("派单内容") : tr("答复");
  const label = saved?.loading ? tr("正在加载完整") + name + '…' : saved?.error ? tr("加载失败，点击重试") : tr("内容未显示完整，点击查看全部") + name;
  const button = `<button type="button" class="older-events" data-text-field="${field}" data-turn="${esc(turn.turn_id)}"${saved?.loading ? ' disabled' : ''}>${label}</button>`;
  return {text:turn[field], button};
}

let previousMenusKey = "";
const detailBodies = new Map<string, () => string>();
const hydratedBodies = new WeakMap<HTMLElement, () => string>();
function lazyDetail(key: string, body: () => string, open: boolean, placeholder: string): string {
  detailBodies.set(key, body);
  return open ? body() : placeholder;
}

function scrollKey(el: HTMLElement, key: string): string {
  const kind = ['step-out', 'diff-view', 'prompt-full'].find(cls => el.classList.contains(cls));
  return JSON.stringify([key, kind]);
}

function openDetail(detail: HTMLDetailsElement) {
  const placeholder = detail.querySelector<HTMLElement>(':scope > [data-lazy-body], :scope > .command-output > div > [data-lazy-body]');
  const key = detail.dataset.key || '';
  const body = detailBodies.get(key);
  if (placeholder && body && hydratedBodies.get(placeholder) !== body) {
    hydratedBodies.set(placeholder, body);
    const template = document.createElement('template');
    template.innerHTML = body();
    const content = template.content.firstElementChild!;
    placeholder.className = content.className;
    placeholder.replaceChildren(...content.childNodes);
    const position = selectedKey && taskLogDetails.get(selectedKey)?.inner.get(scrollKey(placeholder, key));
    if (position) requestAnimationFrame(() => {
      if (placeholder.isConnected && detail.open) placeholder.scrollTop = position;
    });
  }
}

function receiptDelivery(t:Turn):string {
  if(t.stop_state && t.status==='running'){
    const text=t.stop_state==='stopping' ? tr("正在中止…") :
      language==='en'?'Stop unconfirmed. Check the DSH host before writing again.':'中止未确认，仍可能写入文件。请核对原 DSH 宿主。';
    return `<div class="receipt-delivery" role="status">${esc(text)}</div>`;
  }
  if(t.waiting_for_idle && t.status==='running'){
    const wait=t.waiting_for_idle, seconds=Math.ceil(wait.limit_ms/1000);
    const elapsed=Math.max(0,Math.floor((Date.now()-wait.since)/1000));
    const label=wait.reason==='inbox'?
      (language==='en'?'Checking pending DSH messages':'正在核对 DSH 待处理消息'):
      (language==='en'?'Waiting for DSH to finish its current turn':'正在等待 DSH 当前回合结束');
    return `<div class="receipt-delivery" role="status">${esc(label)} · ${elapsed} / ${seconds} ${language==='en'?'s':'秒'}</div>`;
  }
  const delivery=t.terminal_delivery;
  if(!delivery) return '';
  const en=language==='en';
  const states:Record<string,string>=en?
    {staging:'Awaiting receipt',archived:'Archived',queued:'Queued',confirming:'Check delivery',delivered:'Delivered',tool_read:'Confirmed in chat'}:
    {staging:'等待生成回执',archived:'已留档',queued:'待投递',confirming:'投递待核对',delivered:'已送达',tool_read:'对话已确认'};
  const reasons:Record<string,string>=en?
    {requested_abort:'Cancelled by request',reminder_only:'Reminder only',continued:'Continued',silent:'Silent'}:
    {requested_abort:'主动中止',reminder_only:'仅提醒',continued:'已续接',silent:'静默'};
  const status=states[delivery.state];
  if(!status) return '';
  const batch=delivery.batch;
  const parts=[en?'Receipt':'回执',status,reasons[delivery.reason||''],
               batch && (en?'Batch ':'汇总 ')+batch.slice(0,10)].filter(Boolean);
  return `<div class="receipt-delivery" title="${esc(batch||'')}">${esc(parts.join(' · '))}</div>`;
}

function dispatchNotices(t:Turn,key:string):string {
  if(!t.dispatch_notices?.length) return '';
  const en=language==='en';
  const labels:Record<string,string>=en?
    {queued:'Queued',submitted:'Sending',received:'Received',uncertain:'Check delivery',failed:'Failed',cancelled:'Cancelled',expired:'Expired'}:
    {queued:'排队中',submitted:'投递中',received:'已接收',uncertain:'待核对',failed:'失败',cancelled:'已撤销',expired:'已过期'};
  const lines=t.dispatch_notices.map(n=>{
    const when=new Date(n.created_ms).toLocaleString(en?'en':'zh-CN');
    const line=[when,n.sender+' → '+n.target,labels[n.state]||n.state,n.reason].filter(Boolean).join(' · ');
    return '<div>'+esc(line)+'</div>';
  });
  return `<details class="workspace-path" data-key="${esc(key)}" ${expandedKeys.has(key)?'open':''}><summary>${en?'Dispatch notices':'派单提醒'} · ${lines.length}</summary>${lines.join('')}</details>`;
}

function workspaceDetails(t:Turn): string {
  const w=t.workspace;
  if(!w) return '<code>'+esc(t.cwd)+'</code>';
  const en=language==='en';
  const name=(mode:string)=>mode==='in-place'?tr("原地"):mode==='worktree'?'Worktree':
      mode==='read-only'?(en?'Read only':'只读'):tr("智能决定");
  const lines=[
    (en?'Requested ':'请求 ')+(w.requested?name(w.requested):(en?'Chat default ':'沿用对话 ')+name(w.policy))+
      (en?' → Actual ':' → 实际 ')+name(w.actual),
    w.directory,
    ...(w.source!==w.directory?[(en?'Source · ':'源项目 · ')+w.source]:[]),
    ...(w.snapshot==='commit'?[(en?'Committed files only · ':'仅已提交内容 · ')+w.revision]:
        w.snapshot==='working-copy'?[en?'Includes local changes':'含源目录中的本地改动']:
        w.snapshot==='existing'?[en?'Existing checkout':'复用已有工作树']:[]),
    ...(!w.ready && w.waiting_for?.length?[(en?'Waiting for snapshot · ':'等待快照 · ')+w.waiting_for.join(', ')]:[]),
    ...(w.active||w.related).map(r=>(('shared' in r?r.shared:w.shared_with.includes(r.dispatch_id))?(en?'Shared write':'共享写入'):(en?'Same project':'同源任务'))+
      ' · '+executorLabel(r.executor as Executor)+' · '+r.dispatch_id+' · '+
      (r.conversation_id?[state.chat_titles?.[r.conversation_id],r.conversation_id].filter(Boolean).join(' · ')+' · ':'')+r.directory),
  ];
  return lines.map(line=>'<div>'+esc(line)+'</div>').join('');
}

function workspaceRisk(t:Turn): string {
  const active=t.workspace?.active;
  const count=active ? active.filter(peer=>peer.shared).length : t.workspace?.shared_with.length || 0;
  if(!count) return '';
  return '<div class="workspace-warning">'+(language==='en'
    ? 'Sharing this checkout with '+count+' other writers'+(active?'':' at launch')+'. Edit separate files. Changes will not be merged automatically.'
    : (active?'当前':'启动时')+'另有 '+count+(t.workspace?.actual==='worktree'?' 笔任务写入同一工作树。':' 笔原地写单。')+'请分开编辑不同文件，同一文件的修改不会自动合并。')+'</div>';
}

function workspaceTag(kind?: string): string {
  if (kind === 'worktree') return `<span class="ws-tag ws-worktree" title="${tr("本对话的 Git 工作副本")}">Worktree</span>`;
  if (kind === 'in-place') return `<span class="ws-tag ws-inplace" title="${tr("原地编辑工作目录")}">${tr("原地")}</span>`;
  return '';
}

// The dock follows the focused dispatch. Older rounds with children can be
// selected explicitly, without changing the target for a parent reply.
let childFocus: {row:string; dispatch:string; latest:string} | undefined;
function updateChildDock(session?: Session, turn?: Turn): void {
  const dock = document.getElementById('branch-dock');
  if (!dock) return;
  const latest = session?.turns.at(-1)?.dispatch_id || '';
  if (!session || !childFocus || childFocus.row !== rowKey(session) || childFocus.latest !== latest) childFocus = undefined;
  const chosen = childFocus && session?.turns.find(t => t.dispatch_id === childFocus?.dispatch && t.child_count);
  const selected = chosen || turn;
  const owner = selected?.conversation_id;
  const enabled = owner && selected?.child_count && selected.dispatch_id && !demoMode && (!hostConversation || owner === hostConversation);
  const key = JSON.stringify([!!session,enabled && owner,enabled && selected?.dispatch_id,selected?.child_attempt,language]);
  if (dock.dataset.key === key) return;
  dock.dataset.key = key;
  dock.hidden = !session;
  if (!session) { dock.replaceChildren(); return; }
  dock.innerHTML = `<section data-children="${enabled ? esc(selected?.dispatch_id) : ''}"
    data-attempt="${esc(selected?.child_attempt || '')}" data-owner="${enabled ? esc(owner) : ''}"></section>`;
}

function updateHistoryMenu(menu:HTMLElement, html:string) {
  if (!menu.ownerDocument || !menu.childElementCount) {menu.innerHTML = html; return;}
  const template = menu.ownerDocument.createElement('template');
  template.innerHTML = html;
  const rows = new Map<string,HTMLElement>();
  for (const button of menu.querySelectorAll<HTMLElement>('.task-option[data-row],.side-item[data-row]'))
    rows.set(button.dataset.row!,button.closest<HTMLElement>('.conversation-row') || button);
  // Keep each task's DOM and listeners across status changes and reordering.
  for (const button of template.content.querySelectorAll<HTMLElement>('.task-option[data-row],.side-item[data-row]')) {
    const fresh = button.closest<HTMLElement>('.conversation-row') || button;
    const old = rows.get(button.dataset.row!);
    if (old && old.tagName === fresh.tagName) {
      patchLogNode(old, fresh);
      fresh.replaceWith(old);
    }
  }
  menu.replaceChildren(template.content);
}

function render(focusedTurn?: Turn, cohort = computeMultiTaskCohort(state.sessions || []), migrated = false): void {
  if (document.hidden || document.documentElement?.dataset?.panelSuspended === 'true') return;
  detailBodies.clear();
  updateQuota();
  const scroller = document.getElementById('chat-scroll');
  const prevScrollTop = scroller?.scrollTop ?? 0;
  const wasNearBottom = !scroller || (scroller.scrollHeight ?? 0) - (scroller.clientHeight ?? 0) - prevScrollTop <= 48;
  captureExpanded();
  const sessions = state.sessions || [];
  renderQuestionNotices();
  const list = sessions.filter(s => matchesSearch(s) && (allHistory || !hostConversation ||
    !s.display_owner || s.display_owner === hostConversation));
  const pinned = findPinnedSession(sessions);
  const running = list.find((s) => s.status === 'running' && (!state.conversation_id || !s.conversation_id || s.conversation_id === state.conversation_id) && !runningAtPinRelease?.has(runningKey(s)));
  const nextRunningKey = running ? runningKey(running) : '';

  if (pinned && matchesSearch(pinned)) {
    setSelection(pinned);
  } else if (autoFollow && !pinnedTarget && !focusedTurn) {
    const current = list.find(s => rowKey(s) === selectedKey);
    const inspectingLive = current && !current.conversation_id &&
      (current.status === 'running' || (cohort.length >= 2 && cohort.includes(current)));
    if (!state.conversation_id && running && nextRunningKey !== lastRunningJumpKey && (!inspectingLive || runningAtPinRelease)
        && !document.activeElement?.closest('.reply-compose, .question-card')) {
      runningAtPinRelease = null;
      lastRunningJumpKey = nextRunningKey;
      setSelection(running);
    } else if (!selectedKey || !list.some((s) => rowKey(s) === selectedKey)) {
      setSelection(running || list[0]);
    }
  } else if (!selectedKey || !list.some((s) => rowKey(s) === selectedKey)) {
    setSelection(list[0]);
  }

  // Worktrees and DSH workspaces are execution locations, never chat identities.
  type ProjectGroup = { key: string; name: string; root: string; hasRunning: boolean; sessions: Session[] };
  const groups: ProjectGroup[] = [];
  const groupMap = new Map<string, ProjectGroup>();
  const historyIds = state.history_session_ids ? new Set(state.history_session_ids) : null;
  const historyRows = state.history_keys ? orderedRows(list, state.history_keys)
    : list.filter(s => !historyIds || historyIds.has(s.session_id)).sort(taskOrder);
  titleGroups.clear();
  for (const s of sessions) {
    const key = titleGroup(s);
    if (!titleGroups.has(key)) titleGroups.set(key, []);
    titleGroups.get(key)!.push(s);
  }
  for (const s of historyRows) {
    const owner = displayOwner(s);
    const project = state.history_projects?.[owner];
    const standalone = !owner && s.direction === 'local_codex';
    // Panels from servers predating project metadata retain the original directory view.
    const legacy = state.history_projects === undefined && !state.supports_session_detail;
    const gKey = legacy ? s.project_key || s.cwd || s.project || 'unknown' : project?.id || (standalone ? 'local' : 'unknown');
    let g = groupMap.get(gKey);
    if (!g) {
      const name = legacy ? s.project || tr("未命名项目") : standalone ? tr("独立 Codex") : project?.name || tr("项目未知");
      const root = legacy ? s.project_root || s.cwd : project?.id || name;
      g = { key:gKey, name, root, hasRunning:false, sessions:[] };
      groupMap.set(gKey, g);
      groups.push(g);
    }
    if (s.status === 'running') g.hasRunning = true;
    g.sessions.push(s);
  }

  const names = groups.map(g => g.name);
  for (const g of groups) {
    if (state.history_projects && g.root === g.key &&
        (g.name === tr("项目未知") || names.indexOf(g.name) !== names.lastIndexOf(g.name))) {
      let end = 8;
      while (end < g.key.length && groups.some(o => o !== g && o.key.slice(0,end) === g.key.slice(0,end))) end++;
      g.name += ' · ' + g.key.slice(0,end);
    }
  }
  function chatRows(g:ProjectGroup, row:(s:Session)=>string):string {
    if (state.history_projects === undefined && !state.supports_session_detail) return g.sessions.map(row).join('');
    const chats = new Map<string, Session[]>();
    for (const session of g.sessions) {
      const owner = displayOwner(session);
      if (!chats.has(owner)) chats.set(owner, []);
      chats.get(owner)!.push(session);
    }
    return [...chats].map(([owner, rows]) => {
      const title = owner ? chatLabel(owner,state.chat_titles?.[owner] || tr("对话未知")) :
        g.key === 'local' ? tr("未绑定对话") : tr("对话未知");
      const key = 'chat:' + JSON.stringify([g.key,owner]);
      return `<details class="history-chat" data-key="${esc(key)}" ${userToggledGroups.get(key) ?? true ? 'open' : ''}>
        <summary class="history-chat-title" title="${esc(owner || title)}">${esc(title)}</summary>
        ${rows.map(row).join('')}</details>`;
    }).join('');
  }
  const query = searchQuery.trim().toLowerCase();
  const searching = !!query && state.supports_session_detail && state.history_query?.trim().toLowerCase() !== query;
  const emptyHistory = pageFailed ? '' : searching ? tr("正在搜索…") : query ? tr("未找到匹配的任务") : tr("暂无历史任务");
  const more = !historyRows.length && query && !pageFailed && !state.history_more && !state.history_page ? '' : pager(false);
  // Sidebar rows depend on task metadata. A new log event alone does not
  // invalidate either layout or the duplicate-title/time disambiguation.
  const picker = document.getElementById('task-picker') as HTMLDetailsElement | null;
  const sideEl = document.getElementById('side-list');
  const menusKey = (picker || sideEl) && JSON.stringify([language, executorFilter, new Date().toDateString(), selectedKey, state.history_session_ids,
    state.history_projects, state.chat_titles, state.history_keys, more, emptyHistory,
    [...userToggledGroups], list.map(s => [rowKey(s), displayOwner(s), s.project_key, s.project, s.project_root, s.cwd,
      s.executor, s.direction, s.status, taskTitle(s), roundCount(s), firstStart(s), s.turns.at(-1)?.workspace_kind,
      s.turns.length ? turnModel(s.turns[s.turns.length - 1]) : s.model, !!s.dispatch_ids?.length, waitingBadge(s)]),
    list.length === sessions.length ? [] : sessions.map(s => [rowKey(s), s.project_key || s.cwd || s.project, taskTitle(s), s.turns[0]?.started_ms])]);
  const menusChanged = !!menusKey && menusKey !== previousMenusKey;
  if (menusKey) previousMenusKey = menusKey;
  const groupOpen = (g: ProjectGroup, index: number) => userToggledGroups.get('proj:' + g.key)
    ?? (g.hasRunning || index === 0 || g.sessions.some(s => rowKey(s) === selectedKey));
  if (menusChanged && picker) {
    const active = list.find(s => rowKey(s) === selectedKey);
    const avatar = (s: Session) => s.executor === 'dsh' ? MINI_DSH_SVG : MINI_OPENAI_SVG;
    const sessionWsTag = (s: Session) => workspaceTag(s.turns.at(-1)?.workspace_kind);
    const trigger = document.getElementById('task-trigger')!;
    trigger.innerHTML = active ? `${avatar(active)}<span class="task-trigger-title">${esc(taskTitle(active))}</span>${sessionWsTag(active)}${waitingBadge(active) || `<span class="task-count">${tr("{0}轮", roundCount(active))}</span>`}`
      : `<span class="task-trigger-title">${historyRows.length ? tr("切换查看的任务") : emptyHistory || tr("加载失败，点击重试")}</span>`;
    const menu = document.getElementById('task-options')!;
    const html = groups.map((g, i) => `<details class="task-section" data-key="proj:${esc(g.key)}" ${groupOpen(g, i) ? 'open' : ''}>
      <summary class="task-group" aria-label="${esc(g.name)}" title="${esc(g.root)}">${PROJECT_ICONS}<span class="proj-name">${esc(g.name)}</span><span class="proj-count">${g.sessions.length}</span></summary>
      ${chatRows(g, s => conversationRow(s, 'task-options', `<button type="button" class="task-option" data-sid="${esc(s.session_id)}" data-row="${esc(rowKey(s))}" aria-current="${rowKey(s) === selectedKey}" title="${esc(taskTitle(s))}">
        <span class="task-avatar">${avatar(s)}</span><span class="task-copy"><span class="task-title">${esc(taskTitle(s))}</span>
        <small>${sessionWsTag(s)}${waitingBadge(s) || sessionMeta(s)}</small></span>
        <span class="task-tick" aria-hidden="true">${rowKey(s) === selectedKey ? '✓' : ''}</span></button>`))}</details>`).join('') + more;
    if (html !== compactListHtml) {
      const previous = document.activeElement as HTMLElement | null;
      const focused = previous?.closest<HTMLButtonElement>('.task-option')?.dataset.row;
      const folder = previous?.closest('.task-group')?.parentElement?.dataset.key;
      updateHistoryMenu(menu, html || `<div class="empty-side">${emptyHistory}</div>`);
      compactListHtml = html;
      if (picker.open && (focused || folder)) {
        const target = [...menu.querySelectorAll<HTMLElement>('.task-option,.task-group')].find(el =>
          focused ? el.dataset.row === focused : el.parentElement?.dataset.key === folder);
        target?.focus({preventScroll:true});
      }
    }
  }

  // Wide sidebar: collapsible project groups
  if (menusChanged && sideEl) {
    const sideHtml = groups.length
      ? groups
          .map((g, gi) => {
            const dKey = `proj:${g.key}`;
            const isOpen = groupOpen(g, gi);
            const itemsHtml = chatRows(g, s => {
                const firstPrompt = taskTitle(s);
                const dirIcons = s.direction === 'local_codex' ? `<span class="dir-icons" title="${tr("独立 Codex")}">` + MINI_OPENAI_SVG + '</span>' : `<span class="dir-icons" title="Antigravity → ${executorLabel(s.executor)}">${MINI_GEMINI_SVG}${MINI_ARROW_SVG}${s.executor === 'dsh' ? MINI_DSH_SVG : MINI_OPENAI_SVG}</span>`;
                const wsTag = workspaceTag(s.turns.at(-1)?.workspace_kind);
                return conversationRow(s, 'side-list', `
                  <button class="side-item ${rowKey(s) === selectedKey ? 'active' : ''}" data-executor="${s.executor || 'codex'}" data-sid="${esc(s.session_id)}" data-row="${esc(rowKey(s))}">
                    <div class="side-item-head">
                      <span class="side-title">${esc(firstPrompt)}</span>
                      <span class="status-dot ${s.status === 'completed' ? 'done' : esc(s.status)}"></span>
                    </div>
                    <div class="side-meta">${dirIcons}${wsTag}<span class="side-meta-txt">${waitingBadge(s) || sessionMeta(s)}</span></div>
                  </button>`);
              });

            return `
              <details class="proj-group" data-key="${esc(dKey)}" ${isOpen ? 'open' : ''}>
                <summary class="proj-head" title="${esc(g.root)}">
                  ${PROJECT_ICONS}
                  <span class="proj-name">${esc(g.name)}</span>
                  ${g.hasRunning ? '<span class="status-dot running"></span>' : ''}
                  <span class="proj-count">${g.sessions.length}</span>
                </summary>
                <div class="proj-items">${itemsHtml}</div>
              </details>`;
          })
          .join('') + more
      : (emptyHistory ? `<div class="empty-side">${emptyHistory}</div>` : '') + more;

    if (sideHtml !== wideListHtml) {
      const previous = document.activeElement as HTMLElement | null;
      const folder = previous?.closest('.proj-head')?.parentElement?.dataset.key;
      const task = previous?.closest<HTMLElement>('.side-item')?.dataset.row;
      updateHistoryMenu(sideEl, sideHtml);
      wideListHtml = sideHtml;
      sideEl.querySelectorAll<HTMLButtonElement>('.side-item').forEach((btn) => {
        btn.onclick = () => selectSession(btn.dataset.row || btn.dataset.sid || null);
      });
      if (folder || task) {
        [...sideEl.querySelectorAll<HTMLElement>('.proj-head,.side-item')].find(el =>
          task ? el.dataset.row === task : el.parentElement?.dataset.key === folder)?.focus({preventScroll:true});
      }
    }
  }

  refreshConversationMenu?.();
  const sess = list.find((s) => rowKey(s) === selectedKey);
  const feedEl = document.getElementById('chat-feed');
  const metaEl = document.getElementById('thread-meta');
  if (!feedEl) return;
  const previousSid = lastRenderedSid;
  const captureInner = () => {
    const saved = new Map(previousSid ? taskLogDetails.get(previousSid)?.inner : []);
    for (const [key, el] of innerScrollers(feedEl)) saved.set(key, el.scrollTop);
    return saved;
  };
  const deck = document.getElementById('multi-task-deck');
  const deckToggling = deck && deck.hidden === hasDeck(cohort);
  const innerBeforeDeck = sess && rowKey(sess) === previousSid && deckToggling ? captureInner() : null;
  const retainedMeters = new Set<string>();
  const now = displayTime();
  renderMultiTaskDeck(cohort, retainedMeters, now);
  const origin = sess?.turns.at(-1);
  const cardOwner = browseOwner || ((allHistory || searchQuery) && state.deck_conversation);
  const currentOwner = cardOwner ? chatLabel(cardOwner,state.chat_titles?.[cardOwner]) : ownerLabel(origin);
  const ownerDetail = [currentOwner, origin?.session_owner, origin?.initiated_by].filter(Boolean).join('\n');
  const heading = browseOwner ? tr("其他对话任务") : tr("本对话任务");
  const singleOwner = document.getElementById('single-owner');
  if (singleOwner) {
    singleOwner.hidden = hasDeck(cohort);
    singleOwner.querySelector('button')!.textContent = heading;
    const label = singleOwner.querySelector('span')!;
    label.textContent = currentOwner;
    label.hidden = !currentOwner;
    singleOwner.title = ownerDetail;
  }
  const mainHeading = document.getElementById('mt-heading');
  if (mainHeading) mainHeading.textContent = heading;
  const ownerNode = document.getElementById('session-owner');
  if (ownerNode) {
    ownerNode.textContent = currentOwner;
    ownerNode.title = ownerDetail;
    ownerNode.hidden = !currentOwner;
  }
  if (!sess || sess.history_preview) updateChildDock();
  if (sess?.history_preview) {
    syncRouteUi(sess.followup_mode, sess.executor, sess.status, hasDeck(cohort));
    renderContext();
    // Selection triggers an immediate full read. Never render a partial log as complete.
    if (lastRenderedSid !== rowKey(sess)) {
      if (scroller && lastRenderedSid) taskScrollPositions.set(lastRenderedSid, prevScrollTop);
      if (lastRenderedSid && feedEl.ownerDocument) {
        const open = [...feedEl.querySelectorAll<HTMLElement>('details[open][data-key]')].map(el => el.dataset.key!);
        taskLogDetails.set(lastRenderedSid, {open, inner:captureInner()});
      }
      lastRoundMarkup = [];
      lastRenderedSid = null;
      feedEl.textContent = tr("正在加载执行记录…");
      if (metaEl) metaEl.textContent = taskTitle(sess);
    }
    return;
  }
  const sameTask = !!sess && rowKey(sess) === previousSid;
  if (!sameTask) { expandedTurnTexts.clear(); openPrompts.clear(); nativeHistory.clear(); }
  if (sess && openPrompts.size) {
    const valid = new Set(sess.turns.map(t => turnTextKey(rowKey(sess),t,'prompt')));
    for (const key of openPrompts.keys()) if (!valid.has(key)) {
      openPrompts.delete(key);
      expandedTurnTexts.delete(key);
    }
  }
  if (sess) for (const rev of nativeHistory.keys()) {
    if (!sess.turns.some(t => t.dsh_history === rev)) nativeHistory.delete(rev);
  }
  if (!sameTask && previousSid) {
    if (scroller) taskScrollPositions.set(previousSid, prevScrollTop);
    const open = [...feedEl.querySelectorAll<HTMLElement>('details[open][data-key]')].map(el => el.dataset.key!);
    taskLogDetails.set(previousSid, {open, inner:captureInner()});
  }
  const returning = !sameTask && sess ? taskLogDetails.get(rowKey(sess)) : undefined;
  returning?.open.forEach(key => expandedKeys.add(key));

  if (!sess) {
    renderContext();
    for (const key of turnMeters.keys()) if (!retainedMeters.has(key)) turnMeters.delete(key);
    lastRenderedSid = null;
    lastRoundMarkup = [];
    lastSessionTurnKey = '';
    if (typeof syncRailVisibility === 'function') syncRailVisibility();
    paintRunningMeters();
    updateLiveTimers();
    syncRouteUi(state.pending_choice?.followup_mode ?? (demoMode ? state.followup_mode : undefined));
    if (metaEl) metaEl.innerHTML = '';
    feedEl.innerHTML = `
      <div class="empty-chat">
        <div class="empty-emblem">✦</div>
        <div class="empty-title">${tr("暂无执行记录")}</div>
        <div class="empty-sub">${tr("任务启动后，这里会显示执行过程和回复。")}</div>
      </div>`;
    return;
  }

  const latest = sess.turns[sess.turns.length - 1];
  const dispatchId = pinnedTarget?.dispatchId;
  const activeTurn = focusedTurn || (pinned === sess ? findPinnedTurn(sess, dispatchId) : undefined) || latest;
  const activeExecutor = activeTurn?.executor || sess.executor || 'codex';
  syncRouteUi(activeTurn?.followup_mode ?? sess.followup_mode, activeExecutor, activeTurn?.status || sess.status, hasDeck(cohort));
  renderContext(activeTurn, activeExecutor);
  if (focusedTurn) childFocus = undefined;
  updateChildDock(sess, activeTurn);
  const tok = activeTurn?.tokens;

  if (metaEl) {
    metaEl.setAttribute?.('data-executor', activeExecutor);
    const dirLabel = sess.direction === 'local_codex' ? tr("独立 Codex") : executorLabel(activeExecutor);
    const subBits = [
      activeTurn ? turnModel(activeTurn) : sess.model,
      activeTurn?.effort,
      tr("{0} 轮", sess.turns.length),
    ];
    if (tok && typeof tok.total === 'number') subBits.push(usageSummary(tok));
    else if (sess.tokens_used > 0) subBits.push(tr("会话累计 ") + fmtCompactTok(sess.tokens_used) + ' tokens');
    metaEl.innerHTML = `
      <div class="thread-title-group" title="${esc(sess.cwd)}">
        <div class="thread-title-row">
          <span class="thread-name">${esc(sess.project)}</span>
          ${waitingBadge(sess) || (sess.status === 'running' ? `<span class="header-run-dot" title="${tr("执行中")}"></span>` : '')}
        </div>
        <div class="thread-sub"><span class="who">${activeExecutor === 'dsh' ? MINI_DSH_SVG : MINI_OPENAI_SVG}${esc(dirLabel)}</span><span class="info">${subBits.filter(Boolean).map(bit => `<span>${esc(bit!)}</span>`).join('')}</span></div>
      </div>`;
  }

  let holdingActive = false;
  let revealIndex = -1;
  const blocks = sess.turns
    .map((received, idx) => {
      const tKey = received.dispatch_id ? `dispatch:${received.dispatch_id}` : `${rowKey(sess)}:${received.turn_id}`;
      const executor = received.executor || sess.executor || 'codex';
      let meter = turnMeters.get(tKey);
      if (received.status === 'running') {
        if (!retainedMeters.has(tKey)) meter = observeRunningTurn(tKey, received, executor, sessions, now);
      } else if (meter && received.status === 'completed') {
        const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        if (meter.finishAt == null && !reduced) {
          meter.finishAt = Date.now();
          const finishingMeter = meter;
          window.setTimeout(() => {
            if (turnMeters.get(tKey) === finishingMeter) render();
          }, finishDuration);
        }
        if (reduced || (meter.finishAt != null && Date.now() - meter.finishAt >= finishDuration)) {
          meter = undefined;
          if (received === activeTurn) revealIndex = idx;
        }
      } else {
        meter = undefined;
      }
      if (meter) retainedMeters.add(tKey);
      const finishAt = meter?.finishAt;
      const finishing = finishAt != null;
      if (finishing && received === activeTurn) holdingActive = true;
      // Keep the live drawer and its scroll geometry on screen until the full-width glow has played.
      const t = meter?.turn ?? received;
      const isRun = t.status === 'running';

      // Fixed speaker positions: Codex is ALWAYS on the LEFT, Antigravity is ALWAYS on the RIGHT
      const standalone = (t.direction || sess.direction) === 'local_codex';
      const panelReply = received.origin === 'panel';
      const dispatcherName = standalone ? tr("本机用户") : 'Antigravity';
      const dispatcherAvatar = standalone ? '⌘' : GEMINI_SVG;
      const dispatcherAvatarCls = 'avatar-ag';
      const dispatcherOnLeft = false;

      const executorName = executorLabel(executor);
      let inheritedModel = t.dispatcher_model;
      let inheritedEffort = t.dispatcher_effort;
      if (panelReply && (!inheritedModel || !inheritedEffort)) {
        for (let j = idx - 1; j >= 0; j--) {
          const prev = sess.turns[j];
          if (!inheritedModel && prev?.dispatcher_model) inheritedModel = prev.dispatcher_model;
          if (!inheritedEffort && prev?.dispatcher_effort) inheritedEffort = prev.dispatcher_effort;
          if (inheritedModel && inheritedEffort) break;
        }
      }
      const dispatcherLabel = standalone
        ? ''
        : panelReply
          ? (inheritedModel || inheritedEffort ? runLabel(inheritedModel, inheritedEffort, t.status) : '')
          : runLabel(t.dispatcher_model, t.dispatcher_effort, t.status);
      const execLabel = runLabel(turnModel(t), t.effort, t.status, executor === 'codex' && ['priority', 'fast'].includes(t.service_tier || ''));
      const executorAvatar = executor === 'dsh' ? DSH_SVG : OPENAI_SVG;
      const executorAvatarCls = 'avatar-cx';
      const executorOnRight = false;

      // --- 1. Dispatcher bubble (left if Codex, right if Antigravity) ---
      const prompt = turnText(rowKey(sess), t, 'prompt');
      const reply = turnText(rowKey(sess), t, 'final_message');
      const promptLines = (prompt.text || '').split('\n');
      const previewLines = promptLines.slice(0, 6).join('\n');
      const previewText = previewLines.length > 420 ? previewLines.slice(0, 420).replace(/[\uD800-\uDBFF]$/, '') + '…' : previewLines;
      const pKey = turnTextKey(rowKey(sess), t, 'prompt');
      const savedPrompt = expandedTurnTexts.get(pKey);
      const promptOpen = openPrompts.has(pKey) && !prompt.button;
      const fold = t.prompt_revision || promptLines.length > 7 || (prompt.text || '').length > 420;
      const promptLabel = savedPrompt?.loading ? tr("正在加载…") : savedPrompt?.error ? tr("加载失败，点击重试") :
        promptOpen ? tr("收起派单内容") : prompt.button ? tr("查看完整派单内容") : tr("展开完整派单内容（共 {0} 行）",promptLines.length);
      const promptHtml = promptOpen ? `<pre class="prompt-full">${esc(prompt.text)}</pre>` :
        `<div class="rich-body">${formatRichText(fold ? previewText : prompt.text || tr("(等待指令)"))}</div>`;
      const promptToggle = fold ? `<button class="more-prompt" type="button" data-text-field="prompt"
        data-turn="${esc(t.turn_id)}" data-dispatch="${esc(t.dispatch_id || '')}" aria-expanded="${promptOpen}"
        aria-busy="${!!savedPrompt?.loading}">${promptLabel}</button>` : '';

      const method = followupLabel(t.followup_mode);
      const followupTag = method ? `<span class="followup-method">${esc(method)}</span>` : '';
      const dispatchSpeaker = dispatcherOnLeft
        ? `<div class="speaker-line">
             <span class="avatar ${dispatcherAvatarCls}" title="${dispatcherName}">${dispatcherAvatar}</span>
             <span class="speaker-name">${dispatcherName}</span>
             ${dispatcherLabel}
             <span class="round-tag">${tr("第 {0} 轮{1}", idx + 1, standalone ? tr("本机任务") : tr("派单"))}</span>
             ${followupTag}<span class="speaker-time">${esc(fmtClock(t.started_fmt))}</span>
           </div>`
        : `<div class="speaker-line right">
             ${dispatcherLabel}
             <span class="speaker-time">${esc(fmtClock(t.started_fmt))}</span>
             ${followupTag}<span class="round-tag">${tr("第 {0} 轮{1}", idx + 1, standalone ? tr("本机任务") : tr("派单"))}</span>
             <span class="speaker-name">${dispatcherName}</span>
             <span class="avatar ${dispatcherAvatarCls}" title="${dispatcherName}">${dispatcherAvatar}</span>
           </div>`;

      const agBubble = `
        <div class="msg-row ${dispatcherOnLeft ? 'from-left' : 'from-right'}">
          <div class="msg-col ${dispatcherOnLeft ? 'left-dispatch-col' : 'ag-col'}">
            ${dispatchSpeaker}
            <div class="bubble-dispatch ${dispatcherOnLeft ? 'bubble-left' : 'bubble-right'}">
              ${promptHtml}${promptToggle}
            </div>
          </div>
        </div>`;

      // --- 2. Codex (left-side Claude-style editorial response + collapsible execution drawer) ---
      const traceKey = `${tKey}:trace`;
      // Default open while running, cleanly collapsed when completed (unless user explicitly toggled)
      const traceOpen = userToggledTraces.has(traceKey) ? Boolean(userToggledTraces.get(traceKey)) : isRun || t.status === 'failed';

      const durHtml =
        finishing ? fmtDur(received.duration_s) : isRun && t.started_ms != null
          ? liveTimer(t.started_ms)
          : fmtDur(t.duration_s);

      // Deduplicate touched files client-side as well (preserve 'add' over subsequent 'update')
      const dedupFiles: FileSummary[] = [];
      for (const f of t.files || []) {
        const prev = dedupFiles.find((x) => x.path === f.path && x.move_path === f.move_path);
        if (!prev) dedupFiles.push({ ...f });
        else if (f.kind === 'delete') prev.kind = 'delete';
        else if (prev.kind !== 'add') prev.kind = f.kind;
      }

      const terminalBadge = t.status === 'failed'
        ? `<span class="step-pill st-err">${tr("执行失败")}</span>`
        : t.status === 'aborted'
          ? `<span class="step-pill st-run">${tr("已中止")}</span>`
          : t.status === 'unverified' ? `<span class="step-pill">${tr("旧任务的状态待核实")}</span>` : '';
      const waitingCall = t.events.some((ev) => ev.kind === 'command' && ev.phase === 'waiting');
      const waitingFirst = !t.events.length && !t.last_event_ms && !t.omitted_events && !t.omitted_files && !dedupFiles.length;
      const progress = finishing ? tr("执行完成") : waitingFirst ? tr("等待 {0} 返回执行记录", executorName) : waitingCall ? tr("等待命令结果") : tr("正在执行");
      const summaryBits = [terminalBadge || (isRun ? progress : tr("已完成执行"))];
      const lastUpdate = t.last_event_ms || t.started_ms;
      const quiet = isRun && !finishing && !waitingFirst && executor === 'dsh' && lastUpdate
        ? `<span class="quiet-time" data-since="${lastUpdate}"></span>` : '';
      if (t.cmd_count > 0) summaryBits.push(tr("{0} 条命令", t.cmd_count));
      if (dedupFiles.length > 0) summaryBits.push(tr("{0} 个文件", dedupFiles.length));
      if (!isRun && durHtml) summaryBits.push(durHtml);
      const turnRail = isRun || t.status === 'completed' ? turnProgressRail(executor, tKey, meter) : '';
      const eventKey = JSON.stringify([rowKey(sess), t.turn_id]);
      const page = earlierEvents.get(eventKey);
      const offset = t.omitted_events || 0;
      const contiguous = !!page && page.start < offset && page.end >= offset;
      const before = contiguous ? page.start : offset;
      const displayed = contiguous ? [...page.events.slice(0, offset - page.start), ...t.events] : t.events;
      const hasSteps = displayed.length > 0 || before > 0 || !!t.omitted_files;
      const summaryTag = hasSteps ? 'summary' : 'div';
      const traceSummary = `<${summaryTag} class="trace-summary"${t.status === 'completed' ? ' data-complete' : ''}${turnRail ? ` data-progress-key="${esc(tKey)}:task-progress"` : ''}>
          <span class="trace-icon">${finishing ? '✓' : isRun ? '<span class="spinner"></span>' : '✦'}</span>
          <span class="trace-label">${summaryBits.join(tr('，'))}${quiet}</span>
          ${isRun && durHtml ? `<span class="turn-time">${durHtml}</span>` : ''}
          ${turnRail}${t.status === 'completed' ? `<svg class="success-tick" viewBox="0 0 16 16" aria-label="${tr("已完成")}"><path d="m3 8.5 3 3 7-8" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>` : ''}${hasSteps ? '<span class="trace-chevron">▾</span>' : ''}
        </${summaryTag}>`;

      const stepsHtml = displayed
        .map((ev, eIdx) => {
          const eKey = ev.kind === 'command' && ev.call_id ? `${tKey}:call:${ev.call_id}` : `${tKey}:ev:${before + eIdx}`;
          if (ev.kind === 'commentary') {
            const steerMatch = ev.text.match(/^(?:插队指令已送达：|Steer delivered:\s*)/);
            if (steerMatch) {
              return `
                <div class="step step-note step-steer">
                  <span class="steer-badge">${tr("插队已送达")}</span>
                  <div class="step-text">${formatRichText(ev.text.slice(steerMatch[0].length))}</div>
                </div>`;
            }
            return `
              <div class="step step-note">
                <span class="step-icon">💭</span>
                <div class="step-text">${formatRichText(ev.text)}</div>
              </div>`;
          }
          if (ev.kind === 'command') {
            const missingResult = ev.phase === 'waiting' || (!ev.phase && ev.exit_code == null);
            const pending = received.status === 'running' && missingResult;
            const failed = commandFailed(ev);
            const stCls = pending ? 'st-run' : failed ? 'st-err' : ev.exit_code === 0 ? 'st-ok' : '';
            const stText = pending ? (ev.call_id ? tr("等待结果") : tr("运行中")) : ev.phase === 'interrupted' || missingResult ? tr("未收到结果")
              : failed ? (ev.exit_code != null ? tr("退出 {0}", ev.exit_code) : tr("调用失败")) : ev.exit_code === 0 ? tr("通过") : tr("已返回");
            const open = ev.call_id ? (commandExpansion.get(eKey) ?? pending) : expandedKeys.has(eKey);
            const time = pending && ev.started_ms != null ? ' ' + liveTimer(ev.started_ms)
              : ev.duration_s != null ? tr('（{0}）', fmtDur(ev.duration_s)) : '';
            let commandProgress = '';
            if (ev.is_shell !== false && !failed && ev.phase !== 'interrupted') {
              if (pending && isRun) {
                commandProgress = commandProgressRail(true, ev.started_ms);
              } else if (ev.phase === 'returned' || ev.exit_code === 0) {
                commandProgress = commandProgressRail(false);
              }
            }
            return `
              <div class="step">
                <details class="step-box" data-key="${esc(eKey)}" ${ev.call_id ? 'data-call="1"' : ''} ${open ? 'open' : ''}>
                  <summary>
                    <span class="step-icon mono">$</span>
                    <span class="cmd-preview">${ev.call_id ? tr("已调用 ") : ''}${highlightCommand(ev)}</span>
                    <span class="step-pill ${stCls}">${stText}${time}</span>
                  </summary>
                  ${commandProgress}
                  ${pending && !ev.output ? '' : `<div class="command-output"><div>${lazyDetail(eKey, () => renderCommandOutput(ev, ev.output || tr("(无终端输出)")), open && traceOpen, '<pre class="step-out" data-lazy-body></pre>')}</div></div>`}
                </details>
              </div>`;
          }
          if (ev.kind === 'file_change') {
            return (ev.changes || [])
              .map((ch, cIdx) => {
                const cKey = `${eKey}:f:${cIdx}`;
                const type = fileKinds.get(ch.kind) || updatedFile;
                const missingDiff = ch.kind === 'write' ? tr("DSH 未提供原文件状态，无法区分新建或覆盖。") : tr("本次工具记录未附逐行差异。");
                return `
                  <div class="step">
                    <details class="step-box" data-key="${esc(cKey)}" ${expandedKeys.has(cKey) ? 'open' : ''}>
                      <summary>
                        <span class="file-kind ${type.css}">${tr(type.label)}</span>
                        <span class="file-name" ${ch.move_path ? 'data-move' : ''}>${esc(filePathLabel(ch, sess.cwd))}</span>
                        <span class="diff-hint">${ch.diff ? tr("查看变更 ▾") : (ch.kind === 'write' || ch.move_path) ? tr("查看记录 ▾") : tr("文件已更新")}</span>
                      </summary>
                      ${ch.diff ? lazyDetail(cKey, () => `<pre class="diff-view"><code>${diffRows(ch.diff, ch.move_path || ch.path)}</code></pre>`, traceOpen && expandedKeys.has(cKey), '<pre class="diff-view" data-lazy-body></pre>') : `<div class="diff-view">${missingDiff}</div>`}
                    </details>
                  </div>`;
              })
              .join('');
          }
          return '';
        })
        .join('');

      const fileChipsHtml =
        dedupFiles.length > 0
          ? `<div class="touched-row">
              ${dedupFiles
                .map((f) => {
                  const type = fileKinds.get(f.kind) || updatedFile;
                  return `<span class="touched-chip" ${f.move_path ? 'data-move' : ''}><span class="chip-mark ${type.css}">${tr(type.mark)}</span><span>${esc(filePathLabel(f, sess.cwd))}</span></span>`;
                })
                .join('')}
            </div>`
          : '';

      const latestCommentary = [...(t.events || [])].reverse().find((e) => e.kind === 'commentary') as
        | { kind: 'commentary'; text: string }
        | undefined;

      const parent = received.dispatch_id;
      const owned = received.conversation_id && (!hostConversation || received.conversation_id === hostConversation);
      const policy = executor === 'dsh' && (received.receipt_policy === 'silent' ? tr("静默回执") :
        received.receipt_policy === 'normal' ? tr("正常回执") : '');
      const turnWsTag = workspaceTag(t.workspace_kind) + (policy ? `<span class="receipt-policy">${policy}</span>` : '');
      const execSpeaker = executorOnRight
        ? `<div class="speaker-line right">
             ${isRun ? `<span class="live-chip">${finishing ? tr("✓ 已完成") : `<span class="pulse-dot"></span>${tr("执行中")}`}</span>` : ''}
             ${turnWsTag}
             ${execLabel}
             <span class="speaker-name">${executorName}</span>
             <span class="avatar ${executorAvatarCls}" title="${executorName}">${executorAvatar}</span>
           </div>`
        : `<div class="speaker-line">
             <span class="avatar ${executorAvatarCls}" title="${executorName}">${executorAvatar}</span>
             <span class="speaker-name">${executorName}</span>
             ${execLabel}
             ${turnWsTag}
             ${isRun ? `<span class="live-chip">${finishing ? tr("✓ 已完成") : `<span class="pulse-dot"></span>${tr("执行中")}`}</span>` : ''}
           </div>`;

      const stop = stoppable(received);
      const cancelKey = tKey + ':cancel:' + stop?.key;
      const stopState = stop && stopFeedback.get(stop.key);
      const codexBubble = `
        <div class="msg-row ${executorOnRight ? 'from-right' : 'from-left'}">
          <div class="msg-col ${executorOnRight ? 'exec-right-col' : 'codex-col'}">
            ${execSpeaker}
            ${received.dsh_delivery==='unknown'?`<div class="dsh-native">${tr('尚未确认送达，请先核对 DSH 记录，再决定是否继续。')}</div>`:''}
            ${received.dsh_sync_issue ? '<div class="dsh-native">'+esc([
              received.dsh_sync_issue==='missing' ? tr('原生历史暂不可用') : tr('正在补同步'),
              received.dsh_synced_ms ? tr('上次同步 {0}',new Date(received.dsh_synced_ms).toLocaleString(language)):''
            ].filter(Boolean).join(tr('，')))+'</div>' : ''}
            ${received.dsh_scheduled ? '<div class="dsh-native">'+tr('含定时唤醒')+'</div>' : ''}
            ${received.dsh_observed && received.dsh_observed.reply !== received.final_message ?
              nativeEntry(received, received.dsh_observed, true) : ''}
            ${received.dsh_agent || received.dsh_approval_policy ? `<div class="dsh-native">${esc([
              received.transport_kind==='dsh_desktop'?tr('DSH 桌面端'):received.transport_kind==='dsh_headless_bridge'?'Headless':'SDK-Preset',
              received.dsh_agent && tr('模式：{0}',received.dsh_agent),
              received.dsh_permission && tr('权限：{0}',received.dsh_permission),
              received.dsh_approval_policy && tr('审批策略：{0}',received.dsh_approval_policy)
            ].filter(Boolean).join(tr('，')))}</div>` : ''}
            ${parent && owned && app && received.goal ? goalTools(received, esc) : parent && received.goal && received.conversation_id && (owned || isWebMode) ?
              '<button class="goal-history-btn" data-checkpoints="'+esc(received.dispatch_id)+'" data-owner="'+esc(received.conversation_id)+'">'+
              (language==='en'?'Goal progress':'目标进度')+'</button>' : ''}

            <div class="exec-content ${executorOnRight ? 'exec-align-right' : 'exec-align-left'}">
              ${stop ? `<details class="workspace-path" data-key="${esc(cancelKey)}" ${expandedKeys.has(cancelKey) ? 'open' : ''}>
                <summary>${stop.scheduled ? tr("中止当前轮次") : tr("中止本单")}</summary>${stop.scheduled ? `<div class="schedule-stop-hint">${tr("后续计划仍会执行。")}</div>` : ''}<button type="button" class="older-events" data-stop-job="${esc(stop.id)}" data-run="${esc(stop.token)}"${stop.scheduled ? ' data-schedule-stop' : ''}${stopState?.pending ? ' disabled' : ''}>${esc(stopState?.message || (stop.scheduled ? tr("确认中止当前轮次") : tr("确认中止这笔 {0} 任务", executorName)))}</button></details>` : ''}
              ${workspaceRisk(t)}
              ${t.workspace_kind === 'worktree' ? `<details class="workspace-path" data-key="${esc(tKey)}:worktree" ${expandedKeys.has(tKey + ':worktree') ? 'open' : ''}><summary>${tr("本对话的 Git 工作副本")}</summary>${workspaceDetails(t)}</details>` : t.workspace_kind === 'in-place' ? `<details class="workspace-path" data-key="${esc(tKey)}:inplace" ${expandedKeys.has(tKey + ':inplace') ? 'open' : ''}><summary>${tr("原地编辑工作目录")}</summary>${workspaceDetails(t)}</details>` : ''}
              ${usageDetails(t.tokens, t === latest ? sess.tokens_used : undefined, tKey + ':usage')}
              ${
                hasSteps
                  ? `<details class="trace-drawer ${isRun ? 'is-running' : ''}" data-key="${esc(traceKey)}" ${traceOpen ? 'open' : ''}>
                      ${traceSummary}
                      <div class="trace-body">
                        ${before ? `<button type="button" class="older-events" data-turn="${esc(t.turn_id)}" data-before="${before}">${tr("查看更早记录（还有 {0} 条）", before)}</button>` : ''}
                        ${t.omitted_files ? `<small>${tr("另有 {0} 条文件记录", t.omitted_files)}</small>` : ''}
                        ${stepsHtml}
                      </div>
                    </details>`
                  : (isRun || turnRail || t.status === 'completed') ? `<div class="trace-drawer ${isRun ? 'is-running' : ''}">${traceSummary}</div>` : terminalBadge
              }

              ${
                isRun && latestCommentary
                  ? `<div class="live-whisper">${esc(latestCommentary.text)}</div>`
                  : ''
              }

              ${
                !isRun && (reply.text || reply.button)
                  ? `<div class="reply-card ${executorOnRight ? 'reply-right' : 'reply-left'}">
                      <div class="rich-body">${formatRichText(reply.text)}</div>${reply.button}
                      ${fileChipsHtml}
                    </div>`
                  : isRun && !finishing && !waitingCall && t.events.length > 0
                    ? `<div class="thinking-line"><span class="typing-dots"><span></span><span></span><span></span></span><span>${tr("等待 {0} 下一步", executorName)}</span></div>`
                    : fileChipsHtml
              }
              ${receiptDelivery(t)}
              ${received.panel_steer && ['continued','failed'].includes(received.panel_steer.delivery_state || '') ?
                `<div role="status" class="receipt-delivery">${steerStatus(received.panel_steer)}</div>` : ''}
              ${dispatchNotices(t,tKey+':notices')}
            </div>
          </div>
        </div>${nativeEntries(received)}`;

      const canResumeHere = canContinue(received) && received.session_owner !== undefined && !!received.native_session_id;
      const composing = parent && (owned || canResumeHere) && !received.pending_questions?.length && (canContinue(received) ||
        (received === latest && (received.worker_running || received.status === 'running')) || replyDrafts.has(parent));
      const childPanel = parent && owned && received.child_count && !demoMode && received !== latest ?
        `<button type="button" class="branch-open" data-branch-round="${esc(parent)}">${tr("查看本轮子代理")} · ${received.child_count}</button>` : '';
      return `<div class="round-pair${finishing ? ' finishing-turn' : ''}" data-executor="${executor}"${received.origin ? ` data-origin="${esc(received.origin)}"` : ''}>${childPanel}${agBubble}${codexBubble}
        ${parent && received.conversation_id ? questionCards(received, !!owned) : ''}
        ${composing ? `<details class="reply-drawer" data-key="${esc(tKey)}:reply" ${expandedKeys.has(tKey + ':reply') ? 'open' : ''}>
          <summary><span>${canSteer(received) ? (received.transport_kind === 'codex_exec' ? tr("本轮结束后补充") : tr("插队补充")) : tr("回复并继续")}</span><small></small></summary>
          <form class="reply-compose" data-parent="${esc(parent)}">
          <textarea rows="2" required data-editor="reply:${esc(parent)}" maxlength="1000000" aria-label="${tr("回复本轮")}" placeholder="${tr("写下给执行器的回复…")}"></textarea>
          ${!demoMode && canContinue(received) && received.continue_revision ? replyReceiptFields() : ''}
          <div class="reply-actions"><small role="status"></small><button type="submit">${tr("回复并继续")}</button></div>
          <p role="alert" hidden></p></form></details>` : ''}</div>`;
    });

  for (const key of turnMeters.keys()) if (!retainedMeters.has(key)) turnMeters.delete(key);
  const replaceFeed = !sameTask || blocks.length !== lastRoundMarkup.length || blocks.some((block, i) => block !== lastRoundMarkup[i]);
  const selection = window.getSelection?.();
  if (replaceFeed && sameTask && selection && !selection.isCollapsed && feedEl.contains(selection.anchorNode)) {
    feedUpdateDeferred = true;
    return;
  }
  feedUpdateDeferred = false;
  const innerPositions = returning?.inner ?? innerBeforeDeck ?? (sameTask && replaceFeed ? captureInner() : null);
  // Opening a native disclosure changes the DOM immediately. A later poll can simply
  // record its new open attribute if the rest of the inspector markup is identical.
  const withoutDisclosureState = (html: string) => html.replace(/(<details\b[^>]*?) open>/g, '$1 >');
  if (replaceFeed && (!sameTask || blocks.length !== lastRoundMarkup.length || blocks.some((block, i) =>
      block !== lastRoundMarkup[i] && withoutDisclosureState(block) !== withoutDisclosureState(lastRoundMarkup[i] || '')))) {
    replaceCommandFeed(feedEl, blocks, sameTask);
  }
  if (innerPositions?.size) innerScrollers(feedEl).forEach((el, key) => {
    const position = innerPositions.get(key);
    if (position != null && position !== el.scrollTop) el.scrollTop = position;
  });
  lastRoundMarkup = blocks;
  feedEl.querySelectorAll<HTMLButtonElement>('[data-branch-round]').forEach(button => {
    button.onclick = () => {
      childFocus = {row:rowKey(sess),dispatch:button.dataset.branchRound!,latest:latest.dispatch_id || ''};
      render();
      document.querySelector<HTMLButtonElement>('#branch-dock nav button:last-child')?.click();
    };
  });
  const dock = document.getElementById('branch-dock');
  if (dock) bindChildren(dock, esc, compactCommandText, async (owner, dispatch, action, data) => {
    if (hostConversation && hostConversation!==owner || !state.sessions?.some(s=>s.turns.some(t=>
        t.conversation_id===owner && t.dispatch_id===dispatch && t.child_count))) throw Error(language==='en'?'Refresh the panel':'请刷新面板');
    const args = {conversation_id:owner, dispatch_id:dispatch, action, data};
    if (isWebMode) {
      const response = await fetch('/api/dispatch/subagents',{method:'POST',headers:{
          'Content-Type':'application/json','X-Monitor-Action':'subagents'},
          body:JSON.stringify({...args, chat_token:state.chat_tokens?.[owner]})});
      return await response.json();
    }
    if (!app || !connected) throw Error(tr("面板尚未连接，请稍后重试"));
    return (await app.callServerTool({name:'monitor_subagents',arguments:args})).structuredContent;
  });
  feedEl.querySelectorAll<HTMLFormElement>('form[data-parent]').forEach(form => syncReply(form));
  feedEl.querySelectorAll<HTMLFormElement>('form[data-question]').forEach(syncQuestion);
  refreshApprovalClocks();
  lastRenderedSid = rowKey(sess);
  if (typeof syncRailVisibility === 'function') syncRailVisibility();
  paintRunningMeters();
  updateQuietTimes();
  updateLiveTimers();

  // Scroll gently to bottom when a new turn arrives or while running in autoFollow
  const turnKey = `${sess.session_id}:${activeTurn?.turn_id || ''}:${activeTurn?.events?.length || 0}:${activeTurn?.status || ''}:${activeTurn?.last_event_ms ?? ''}:${activeTurn?.omitted_events || 0}:${rowKey(sess)}`;
  const turnChanged = turnKey !== lastSessionTurnKey;
  if (!holdingActive) lastSessionTurnKey = turnKey;
  const savedTop = !sameTask ? taskScrollPositions.get(rowKey(sess)) : undefined;
  if (scroller && savedTop != null) {
    scroller.scrollTop = savedTop;
  } else if (scroller && sameTask && (migrated || !wasNearBottom || !turnChanged || !autoFollow || holdingActive)) {
    scroller.scrollTop = prevScrollTop;
  } else if (autoFollow && (!sameTask || wasNearBottom) && !holdingActive && (turnChanged || revealIndex >= 0)) {
    if (scroller) {
      // Initial placement must finish before the reader can scroll the new task.
      const behavior = sameTask && !window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'smooth' : 'instant';
      if (revealIndex >= 0) {
        const column = feedEl.children.item(revealIndex)?.querySelector('.codex-col');
        column?.scrollIntoView({ behavior:'instant', block:'start' });
        if (column && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
          column.animate([{opacity:.75}, {opacity:1}], {duration:220, easing:'ease-out'});
        }
      } else if (activeTurn && activeTurn !== latest) {
        feedEl.children.item(sess.turns.indexOf(activeTurn))?.scrollIntoView({ behavior, block: 'start' });
      } else {
        scroller.scrollTo({ top: scroller.scrollHeight, behavior });
      }
    }
  }
  revealQuestion();
}

function isDashboardState(value: unknown): value is DashboardState {
  if (!value || typeof value !== 'object') return false;
  const data = value as DashboardState;
  if (data.changed === false) return typeof data.fingerprint === 'string' && !!data.fingerprint;
  if ([data.fingerprint, data.focus_session_id, data.focus_dispatch_id, data.catalog_cwd].some((value) => value !== undefined && typeof value !== 'string')) return false;
  const validExecutor = (value: unknown) => value === 'codex' || value === 'dsh';
  if (data.conversation_id !== undefined && typeof data.conversation_id !== 'string') return false;
  if (data.history_keys !== undefined && (!Array.isArray(data.history_keys)
      || !data.history_keys.every(k=>Array.isArray(k) && k.length === 3 && k.every(id=>typeof id === 'string')))) return false;
  if (data.supports_task_paging) {
    if (!Array.isArray(data.sessions) || !Array.isArray(data.deck_keys) || !Array.isArray(data.history_keys)) return false;
    const rows = new Set(data.sessions.map(s => s && rowKey(s)));
    if (![...data.deck_keys,...data.history_keys].every(k => rows.has(JSON.stringify(k)))) return false;
    if (![data.deck_page,data.deck_total,data.history_page,data.history_total].every(v => Number.isSafeInteger(v) && v! >= 0)) return false;
  }
  if (data.history_session_ids !== undefined && (!Array.isArray(data.history_session_ids)
      || !data.history_session_ids.every(id => typeof id === 'string'))) return false;
  if (data.route_executor != null && !validExecutor(data.route_executor)) return false;
  if (data.pending_choice != null && (typeof data.pending_choice.dispatch_id !== 'string' || typeof data.pending_choice.prompt !== 'string')) return false;
  if (data.executors && [data.executors.codex, data.executors.dsh].some((e) => typeof e?.available !== 'boolean')) return false;
  return Array.isArray(data.sessions) && data.sessions.every((session) =>
    session && (session.executor === undefined || validExecutor(session.executor)) && typeof session.session_id === 'string' && Array.isArray(session.turns)
    && (session.dispatch_ids === undefined || (Array.isArray(session.dispatch_ids) && session.dispatch_ids.every((id) => typeof id === 'string')))
    && session.turns.every((turn) => turn && (turn.executor === undefined || validExecutor(turn.executor)) && typeof turn.turn_id === 'string' && typeof turn.status === 'string'
      && typeof turn.prompt === 'string' && typeof turn.final_message === 'string'
      && Array.isArray(turn.files) && turn.files.every((file) =>
        file && typeof file.path === 'string' && (file.move_path === undefined || typeof file.move_path === 'string'))
      && Array.isArray(turn.events) && turn.events.every((event) => event && typeof event.kind === 'string'
        && (event.kind !== 'commentary' || typeof event.text === 'string')
        && (event.kind !== 'file_change' || (Array.isArray(event.changes) && event.changes.every((change) =>
          change && typeof change.path === 'string' && typeof change.diff === 'string'
          && (change.move_path === undefined || typeof change.move_path === 'string')))))));
}

function applyIncoming(next: DashboardState, preserveSelection = false): void {
  if (upgradeConversation && next.conversation_id === upgradeConversation) {
    const pending = next.pending_choice;
    if (pending && !pending.followup_mode) pending.followup_mode = upgradeMethods.get(pending.dispatch_id);
    for (const session of next.sessions ?? []) {
      for (const turn of session.turns) {
        if (!turn.followup_mode && turn.dispatch_id) {
          turn.followup_mode = upgradeMethods.get(turn.dispatch_id)
            ?? (turn.parent_dispatch_id ? upgradeMethods.get(turn.parent_dispatch_id) : undefined);
          if (turn.followup_mode) upgradeMethods.set(turn.dispatch_id, turn.followup_mode);
        }
      }
    }
  }
  const pendingId = next.pending_choice?.dispatch_id;
  if (pendingId && next.sessions?.some(s => matchesDispatch(s, pendingId))) {
    dispatchedChoices.add(pendingId);
    next = {...next, pending_choice:null};
  } else if (pendingId && dispatchedChoices.has(pendingId)) {
    // An embedded host can replay the original tool result after a choice.
    if (state.conversation_id === next.conversation_id && state.pending_choice?.dispatch_id !== pendingId) return;
    next = {...next, pending_choice:null};
  }
  lastConfirmedAt = Date.now();
  if (typeof next.server_time_ms === 'number' && Number.isFinite(next.server_time_ms)) {
    quotaClockOffset = next.server_time_ms - performance.now();
  }
  const resumeClock = clockFrozen;
  freezeClocks(false);
  if (resumeClock) scheduleClock();
  if (next.fingerprint) lastFingerprint = next.fingerprint;
  if (next.changed === false) {
    if (pageFailed && historyPage === state.history_page && deckPage === state.deck_page) {
      pageFailed = false;
      render();
    }
    updateQuota();
    return;
  }
  const updateNotice = document.getElementById('service-update');
  if (updateNotice) updateNotice.hidden = (next.history_version || 0) >= 3 || !next.sessions?.length;
  if (state.conversation_id !== next.conversation_id) choiceError = '';
  if (next.conversation_id !== state.conversation_id) { document.querySelector<HTMLDialogElement>('.goal-history')?.close();selectedInitiator='';ownerPicks.clear();nativeDrafts.clear(); }
  if (next.conversation_id && next.conversation_id !== state.conversation_id) {
    try { autoFollow = localStorage.getItem('ag_monitor_follow:' + next.conversation_id) !== 'off'; } catch { /* embedded storage may be disabled */ }
    syncFollowUi();
  }
  const sessions = next.sessions || [];
  if (next.supports_task_paging) {
    historyPage = next.history_page ?? 0;
    deckPage = next.deck_page ?? 0;
    listRevision = next.list_revision || '';
    pageFailed = false;
  }
  const previous = state.conversation_id === next.conversation_id && state.pending_choice?.dispatch_id;
  if (previous && previous !== pendingId && sessions.some(s => matchesDispatch(s, previous))) {
    dispatchedChoices.add(previous);
    if (confirmingDispatches.has(previous) && pendingId) deferredDispatch = pendingId;
  }
  for (const session of sessions) for (const turn of session.turns) {
    const receipts = [...(turn.question_replies || []), ...(turn.pending_questions || []).map(q => q.latest_reply), turn.latest_question_reply];
    for (const receipt of receipts) {
      if (receipt && receipt.dispatch_id === turn.dispatch_id && receipt.conversation_id === turn.conversation_id) recordReceipt(receipt);
    }
  }
  const conversation = next.conversation_id || '';
  const reset = conversation !== (state.conversation_id || '');
  if (reset) {
    receiptDrafts.clear();
    deckExpanded = false;
    // Never carry an open settings dialog to another chat.
    for (const id of ['model-settings', 'defaults-dialog', 'workspace-dialog','dispatch-tools']) {
      const dialog = document.getElementById(id) as HTMLDialogElement | null;
      if (dialog?.open) dialog.close();
    }
    defaultsDraft = {};
    modelError = '';
  }
  if (browseOwner && hostConversation) {
    const old = state.sessions?.find(s => rowKey(s) === selectedKey);
    const current = old && sessions.find(s => s.session_id === old.session_id && s.executor === old.executor &&
      displayOwner(s) !== browseOwner && s.conversation_id === displayOwner(s) &&
      (s.turns.at(-1)?.owner_revision ?? 0) > (old.turns.at(-1)?.owner_revision ?? 0));
    if (current && old && displayOwner(old) === browseOwner) {
      browseOwner = displayOwner(current) === hostConversation ? '' : displayOwner(current);
      deckPage = 0;
      listRevision = '';
      if (!browseOwner) {
        homeSelection = null;
        allHistory = false;
        historyPage = 0;
        syncHistoryScopes();
      }
      setSelection(current);
      inspectedSession = selectedKey;
      deckExpanded = false;
      lastFingerprint = '';
    }
  }
  const cohort = computeMultiTaskCohort(sessions, conversation, next);
  let migrated = false;
  if (!reset) {
    // A pending dispatch may already have a saved reading position while another card is selected.
    for (const s of sessions) {
      for (const did of s.dispatch_ids || []) {
        if (did === s.session_id) continue;
        const alias = rowKey(s,did);
        const editor = editorPositions.get(alias);
        if (editor) {
          editorPositions.set(rowKey(s), editor);
          editorPositions.delete(alias);
        }
        const top = taskScrollPositions.get(alias);
        if (top != null) {
          taskScrollPositions.set(rowKey(s), top);
          taskScrollPositions.delete(alias);
        }
        const details = taskLogDetails.get(alias);
        if (details) {
          taskLogDetails.set(rowKey(s), details);
          taskLogDetails.delete(alias);
        }
        if (selectedKey === alias) setSelection(s);
        if (inspectedSession === alias) inspectedSession = rowKey(s);
        if (lastRenderedSid === alias) {
          lastRenderedSid = rowKey(s);
          migrated = true;
        }
      }
    }
  }
  if (conversation) {
    if (reset) {
      inspectedSession = null;
      followedStart = -1;
      observedRounds.clear();
    }
    const scoped = cohort.filter(matchesSearch);
    const ordered = scoped.map((s) => ({ s, key: runningKey(s), started: s.turns.at(-1)?.started_ms || 0 }))
      .sort((a, b) => b.started - a.started);
    const newest = ordered.find((r) => !observedRounds.has(r.key) && r.started >= followedStart);
    const currentSelected = sessions.find(s => rowKey(s) === selectedKey);
    const keepSelection = !reset && currentSelected &&
      (currentSelected.status === 'running' || rowKey(currentSelected) === inspectedSession || !!next.history_page || !!next.deck_page);
    if (!preserveSelection && !keepSelection && autoFollow && newest && !pinnedTarget && !document.activeElement?.closest('.reply-compose, .question-card')
        && (!reset || newest.s.status === 'running' && !viewedConversation)) setSelection(newest.s);
    if (ordered.length) followedStart = Math.max(followedStart, ordered[0].started);
    observedRounds = new Set(ordered.map((r) => r.key));
  }
  const cliVersion = next.executors?.codex.version;
  if (cliVersion !== state.executors?.codex.version && dialogModelExecutor === 'codex') {
    const dialog = document.getElementById('model-settings') as HTMLDialogElement | null;
    if (dialog?.open) {
      catalogRequest++;
      delete dialog.dataset.queried;
    }
  }
  state = next;
  releasePanel?.localVersion(cliVersion);
  const explicitFocus = !!(next.focus_session_id || next.focus_dispatch_id);
  if (explicitFocus) {
    inspectedSession = null;
    pinnedTarget = { sessionId: next.focus_session_id, dispatchId: next.focus_dispatch_id };
    pinResolved = false;
    runningAtPinRelease = null;
  }
  const pinned = findPinnedSession(sessions);
  let focusedTurn: Turn | undefined;
  if (pinned && pinnedTarget) {
    const dispatchId = pinnedTarget.dispatchId;
    const exact = !dispatchId || matchesDispatch(pinned, dispatchId);
    if ((explicitFocus || (exact && !pinResolved)) && !matchesSearch(pinned)) {
      searchQuery = '';
      const search = document.getElementById('side-search') as HTMLInputElement | null;
      if (search) search.value = '';
      const narrow = document.getElementById('picker-search') as HTMLInputElement | null;
      if (narrow) narrow.value = '';
    }
    if (exact) pinResolved = true;
    const targetTurn = findPinnedTurn(pinned, dispatchId);
    if (targetTurn && ['completed', 'failed', 'aborted'].includes(targetTurn.status)) {
      setSelection(pinned);
      if (matchesSearch(pinned)) focusedTurn = targetTurn;
      pinnedTarget = null;
      runningAtPinRelease = new Set(sessions.filter((s) => s.status === 'running').map(runningKey));
    }
  }
  render(focusedTurn, cohort, migrated && !explicitFocus);
  scheduleClock();
  schedulePoll();
}

async function loadEarlier(button: HTMLButtonElement): Promise<void> {
  const session = state.sessions?.find(s => rowKey(s) === selectedKey);
  const turn = session?.turns.find(t => t.turn_id === button.dataset.turn);
  if (!session || !turn) return;
  const epoch = stateEpoch, before = Number(button.dataset.before);
  const key = JSON.stringify([rowKey(session), turn.turn_id]);
  button.disabled = true;
  try {
    const params = {session_id: session.session_id, turn_id: turn.turn_id, dispatch_id: turn.dispatch_id || ''};
    let page: EventPage | undefined;
    if (isWebMode) {
      const response = await fetch('/api/history?' + new URLSearchParams({...webHistoryScope(), ...params, before:String(before)}));
      if (response.ok) page = await response.json();
    } else if (app) {
      const response = await app.callServerTool({name: 'get_monitor_events', arguments: {
        ...params, before, all_history: allHistory, conversation_id: panelConversation() || state.conversation_id || '',
      }});
      if (!response.isError) page = response.structuredContent as EventPage | undefined;
    }
    if (epoch !== stateEpoch) return;
    if (!page || !Array.isArray(page.events) || page.end !== before || page.start >= before) throw Error();
    const tail = earlierEvents.get(key);
    earlierEvents.set(key, tail?.start === page.end ? {start: page.start, end: tail.end, events: [...page.events, ...tail.events]} : page);
    render();
  } catch {
    button.disabled = false;
    button.textContent = tr("加载失败，点击重试");
  }
}

function questionTextKey(turn: Turn, question: PendingQuestion) {
  return JSON.stringify([turn.conversation_id, turn.dispatch_id, question.attempt_id, question.question_id, question.detail_revision]);
}

const nativeHistory = new Map<string,NativePage>();
function nativeTitle(entry:DshEntry, observed=false) {
  const origin = observed ? tr('原生回合') : entry.source==='schedule' ? tr('定时唤醒') :
    entry.source==='user' ? tr('桌面输入') : tr('原生回合');
  const host = entry.host==='desktop' ? tr('DSH 桌面端') : entry.host==='sdk' ? tr('常驻 SDK') : '';
  const status = entry.status==='running' ? tr('执行中') : entry.status==='completed' ? tr('已完成') :
    entry.status==='cancelled' ? tr('已取消') : entry.status==='interrupted' ? tr('已中断') : tr('执行失败');
  const date = entry.time ? new Date(entry.time).toLocaleString(language, {month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}) : '';
  return [origin+tr('（{0}）',status), entry.scheduled && !observed ? tr('含定时唤醒') : '',
    (entry.plan_count||0)>1 ? tr('{0} 个计划',entry.plan_count) : '',host,date].filter(Boolean).join(tr('，'));
}
function nativeButton(turn:Turn,label:string,seq:number|string,start=0) {
  return `<button type="button" class="older-events" data-native-seq="${esc(String(seq))}"
    data-turn="${esc(turn.turn_id)}" data-start="${start}">${esc(label)}</button>`;
}
function nativeEntry(turn:Turn,entry:DshEntry,observed=false) {
  const full = (entry.truncated || entry.has_earlier) && turn.dsh_history;
  const message = entry.reply || (entry.status==='running'||entry.truncated ? '' : tr('本轮无文字回复'));
  return `<div class="dsh-external"><small>${esc(nativeTitle(entry,observed))}</small>
    ${entry.prompt && !observed ? '<p class="dsh-prompt">'+esc(entry.prompt)+'</p>' : ''}
    <p>${esc(message)}${entry.truncated ? '…' : ''}</p>
    ${full ? nativeButton(turn,tr('查看完整回合'),entry.seq) : ''}</div>`;
}
function nativeEntries(turn:Turn) {
  const page = turn.dsh_history && nativeHistory.get(turn.dsh_history);
  if (!page) {
    const previous = turn.dsh_history && (turn.dsh_earlier || turn.omitted_dsh_external)
      ? nativeButton(turn,tr('浏览原生历史'),'latest') : '';
    return previous+(turn.dsh_external||[]).map(entry=>nativeEntry(turn,entry)).join('');
  }
  const {entry,length,start,next,previous_seq,next_seq} = page;
  const controls = [
    previous_seq===null?'':nativeButton(turn,tr('上一回合'),previous_seq),
    start ? nativeButton(turn,tr('上一页'),entry.seq,Math.max(0,start-4000)) : '',
    next===null?'':nativeButton(turn,tr('下一页'),entry.seq,next),
    next_seq===null?'':nativeButton(turn,tr('下一回合'),next_seq),
    nativeButton(turn,tr('收起'),'close')
  ].join('');
  return `<div class="dsh-external dsh-reader" tabindex="-1"><small>${esc(nativeTitle(entry))}</small>
    <div class="dsh-reader-pages">${controls}</div><p>${esc(page.text||tr('本轮无文字回复'))}</p>
    <small>${length ? start+1 : 0}–${next ?? length} / ${length}</small></div>`;
}
async function readNativePage(button:HTMLButtonElement) {
  const session = state.sessions?.find(s => rowKey(s) === selectedKey);
  const turn = session?.turns.find(t => t.turn_id === button.dataset.turn);
  const revision = turn?.dsh_history, seq=button.dataset.nativeSeq;
  if (!session || !turn || !revision || !seq) return;
  if (seq==='close') { nativeHistory.delete(revision); render(); return; }
  const epoch = stateEpoch;
  const args={session_id:session.session_id,turn_id:turn.turn_id,dispatch_id:turn.dispatch_id||'',
    field:'dsh:'+seq, revision};
  const start=Number(button.dataset.start||0);
  button.disabled=true;
  try {
    let result: NativePage|undefined;
    if (isWebMode) {
      const response=await fetch('/api/text?'+new URLSearchParams({...webHistoryScope(), ...args,start:String(start)}));
      if (response.ok) result=await response.json();
    } else if (app) {
      const response=await app.callServerTool({name:'get_monitor_text',arguments:{...args,start,
        conversation_id:panelConversation()||state.conversation_id||'',all_history:allHistory}});
      if (!response.isError) result=response.structuredContent as NativePage|undefined;
    }
    if (stateEpoch!==epoch || selectedKey!==rowKey(session) ||
        !state.sessions?.some(s=>rowKey(s)===selectedKey && s.turns.some(t=>t.dsh_history===revision))) return;
    if (!result?.entry || typeof result.text!=='string' || result.start!==start) throw Error();
    nativeHistory.clear();
    nativeHistory.set(revision,result);
    render();
    const reader=document.querySelector<HTMLElement>('.dsh-reader');
    reader?.focus({preventScroll:true});
    reader?.scrollIntoView({block:'start',behavior:'instant'});
  } catch { button.textContent=tr('加载失败，点击重试'); }
  finally { button.disabled=false; }
}

async function loadTurnText(button: HTMLButtonElement): Promise<void> {
  const field = button.dataset.textField;
  const session = state.sessions?.find(s => rowKey(s) === selectedKey);
  const turn = session?.turns.find(t => t.turn_id === button.dataset.turn &&
    (field !== 'prompt' || (t.dispatch_id || '') === button.dataset.dispatch));
  if (!session || !turn || !field) return;
  const detail = field.startsWith('question:') && turn.pending_questions?.find(q => q.question_id === field.slice(9));
  if (!detail && field !== 'prompt' && field !== 'final_message') return;
  const revision = detail ? detail.detail_revision : field === "prompt" ? turn.prompt_revision : turn.final_message_revision;
  const key = detail ? questionTextKey(turn, detail) : turnTextKey(rowKey(session), turn, field as TextField);
  if (field === 'prompt') {
    const top = openPrompts.get(key);
    if (top != null) {
      openPrompts.delete(key);
      if (expandedTurnTexts.get(key)?.loading) expandedTurnTexts.delete(key);
      render();
      restorePromptButton(turn,top);
      return;
    }
    openPrompts.set(key,document.getElementById('chat-scroll')?.scrollTop ?? 0);
    if (!revision || expandedTurnTexts.get(key)?.text !== undefined) {
      render();
      restorePromptButton(turn);
      return;
    }
  }
  if (!revision || expandedTurnTexts.get(key)?.loading) return;
  const loading = {loading:true};
  expandedTurnTexts.set(key, loading);
  const epoch = stateEpoch;
  const scope = {conversation_id:panelConversation() || state.conversation_id || '', all_history:allHistory};
  const params = {session_id:session.session_id, turn_id:turn.turn_id, dispatch_id:turn.dispatch_id || '', field, revision};
  const chunks: string[] = [];
  render();
  try {
    let start = 0;
    while (true) {
      let page: {text?: unknown; next?: unknown} | undefined;
      if (isWebMode) {
        const response = await fetch('/api/text?' + new URLSearchParams({...webHistoryScope(), ...params, start:String(start)}));
        if (response.ok) page = await response.json();
      } else if (app) {
        const response = await app.callServerTool({name:'get_monitor_text', arguments:{...params, ...scope, start}});
        if (!response.isError) page = response.structuredContent;
      }
      if (epoch !== stateEpoch || expandedTurnTexts.get(key) !== loading || selectedKey !== rowKey(session)) return;
      if (field === 'prompt' && !state.sessions?.some(s => rowKey(s) === selectedKey &&
        s.turns.some(t => turnTextKey(selectedKey!,t,'prompt') === key))) return;
      if (!page || typeof page.text !== 'string' || !page.text.length) throw Error();
      chunks.push(page.text);
      if (page.next === null) break;
      if (typeof page.next !== 'number' || !Number.isSafeInteger(page.next) || page.next !== start + Array.from(page.text).length) throw Error();
      start = page.next;
    }
    const text = chunks.join('');
    if (detail && !Array.isArray(JSON.parse(text))) throw Error();
    expandedTurnTexts.set(key, {text});
  } catch {
    if (expandedTurnTexts.get(key) === loading) {
      expandedTurnTexts.set(key, {error:true});
      if (field === 'prompt') { openPrompts.delete(key); lastFingerprint = ''; }
    }
  } finally {
    if (expandedTurnTexts.get(key) === loading) {
      expandedTurnTexts.delete(key);
      openPrompts.delete(key);
    }
    if (selectedKey === rowKey(session) && epoch === stateEpoch) {
      const focus = document.activeElement === document.body || document.activeElement?.matches('.more-prompt');
      render();
      if (focus && field === 'prompt') restorePromptButton(turn);
    }
  }
}

async function connectHost(): Promise<void> {
  if (!app || connecting || Date.now() < retryAfter) return;
  connecting = true;
  const current = app;
  try {
    await current.connect(undefined, {timeout: 5000});
    connected = true;
    releasePanel?.opened();
    retryDelay = 500;
    applyTheme(userPinnedTheme || current.getHostContext()?.theme);
  } catch {
    setLiveBadge(false, "重连中");
    await current.close().catch(() => {});
    app = newApp();
    bindHost(app);
    retryAfter = Date.now() + retryDelay;
    retryDelay = Math.min(8000, retryDelay * 2);
  } finally {
    connecting = false;
  }
}

let pollTimer = 0;
let clockTimer = 0;
let panelStarted = false;
let panelSuspended = false;
let paneIntersecting = true;
let paneUnloaded = false;
let paneDisposed = false;
let quietPolls = 0;
let paneObserver: IntersectionObserver | undefined;
let railObserver: IntersectionObserver | undefined;
const observedRails = new Set<HTMLElement>();

function syncRailVisibility() {
  if (!railObserver) return;
  const rails = new Set(document.querySelectorAll<HTMLElement>('.turn-progress.is-waiting, .command-progress.is-waiting, .typing-dots, .fast-switch'));
  for (const el of observedRails) if (!rails.has(el)) {
    railObserver.unobserve(el);
    el.removeAttribute('data-offscreen');
    observedRails.delete(el);
  }
  for (const el of rails) if (!observedRails.has(el)) {
    observedRails.add(el);
    railObserver.observe(el);
  }
}

// A submission acknowledges durable work. It must never replace the visible deck.
let receiptDirty = false;
let receiptTimer: number | undefined;
function requestReceiptRefresh() {
  receiptDirty = true;
  if (receiptTimer !== undefined) return;
  receiptTimer = window.setTimeout(() => {
    receiptTimer = undefined;
    if (receiptDirty) void pollNow();
  }, 35);
}

function schedulePoll() {
  if (!panelStarted || panelSuspended || paneDisposed) return;
  window.clearTimeout(pollTimer);
  const urgent = state.pending_choice || choiceChecks.size;
  const running = state.sessions?.some(s =>
    s.status === 'running' || s.turns.some(t => t.worker_running || t.status === 'running' || t.compact_action?.state === 'running'));
  // A busy worker can stay quiet for minutes. Keep confirmations and the first
  // poll fast, then bound the cost of both streaming and unchanged responses.
  const delay = urgent || !lastFingerprint ? 800 : running
    ? Math.min(3200, 1400 + quietPolls * 600)
    : Math.min(4800, Math.max(800, quietPolls * 800));
  pollTimer = window.setTimeout(() => { void pollNow(); }, delay);
}

function syncPanelVisibility() {
  const suspended = paneDisposed || paneUnloaded || document.hidden || !paneIntersecting;
  if (!!suspended === panelSuspended) return;
  panelSuspended = !!suspended;
  if (document.documentElement.dataset) document.documentElement.dataset.panelSuspended = String(panelSuspended);
  window.clearTimeout(pollTimer);
  window.clearTimeout(clockTimer);
  if (panelSuspended) {
    for (const fill of document.querySelectorAll<HTMLElement>('.turn-fill')) fill.getAnimations().forEach(a => a.cancel());
  } else {
    quietPolls = 0;
    render();
    void pollNow();
    scheduleClock();
  }
}

function scheduleClock() {
  if (!panelStarted || panelSuspended || paneDisposed) return;
  window.clearTimeout(clockTimer);
  const live = !clockFrozen && turnMeters.size > 0;
  const quotaOpen = document.getElementById('codex-quota-card')?.matches?.(':popover-open');
  const approvalOpen = document.querySelectorAll('[data-countdown]').length > 0;
  if (!live && !quotaOpen && !approvalOpen) return;
  clockTimer = window.setTimeout(() => {
    if (live) { updateQuietTimes(); paintRunningMeters(); updateLiveTimers(); }
    if (quotaOpen) updateQuota();
    if (approvalOpen) refreshApprovalClocks();
    scheduleClock();
  }, 1000);
}

function startPanelTimers() {
  if (paneDisposed) return;
  panelStarted = true;
  document.addEventListener?.('visibilitychange', syncPanelVisibility);
  window.addEventListener('pagehide', () => { paneUnloaded = true; syncPanelVisibility(); });
  window.addEventListener('pageshow', () => { paneUnloaded = false; syncPanelVisibility(); });
  document.getElementById('codex-quota-card')?.addEventListener?.('toggle', scheduleClock);
  if (typeof IntersectionObserver !== 'undefined') {
    if (!isWebMode) {
      paneObserver = new IntersectionObserver(entries => {
        paneIntersecting = entries[entries.length - 1].isIntersecting;
        syncPanelVisibility();
      });
      paneObserver.observe(document.documentElement);
    }
    railObserver = new IntersectionObserver(entries => {
      for (const entry of entries) {
        const el = entry.target as HTMLElement;
        if (!observedRails.has(el)) continue;
        if (entry.isIntersecting) el.removeAttribute('data-offscreen');
        else el.setAttribute('data-offscreen', '');
      }
    });
    syncRailVisibility();
  }
  syncPanelVisibility();
  schedulePoll();
  scheduleClock();
}

async function pollNow(afterSync?: () => void): Promise<void> {
  if (demoMode) return;
  const epoch = stateEpoch;
  const localeAtRequest = languageRevision;
  if (document.hidden || panelSuspended || paneDisposed || pollInFlight === epoch || (detailEpoch && detailEpoch === epoch)) return;
  if (choiceBusy) { schedulePoll(); return; }
  pollInFlight = epoch;
  if (receiptDirty) {
    receiptDirty = false;
    lastFingerprint = '';
    quietPolls = 0;
  }
  const pendingId = state.pending_choice?.dispatch_id || '';
  const pendingCheck = choiceChecks.get(pendingId);
  const conversation = hostConversation || pendingCheck?.conversation || panelConversation();
  const check = pendingCheck?.conversation === conversation ? pendingCheck : undefined;
  // A manual selection in All history is a preference, not a host binding.
  // Let pending tasks take priority without changing where confirmations go.
  const preferOwner = allHistory && !hostConversation && !check && state.supports_overview_owner;
  const requestedRow = selectedKey;
  const selectedRow = state.sessions?.find(s => rowKey(s) === requestedRow);
  const paging: Record<string,string> = {};
  if (state.supports_task_paging) {
    if (listRevision && (historyPage || deckPage)) {
      paging.list_revision = listRevision;
      if (historyPage === state.history_page && state.history_keys?.length) paging.anchor = JSON.stringify(state.history_keys[0]);
    }
    if (selectedRow) {
      paging.focus_executor = selectedRow.executor || 'codex';
      paging.focus_owner = selectedRow.conversation_id || '';
    }
  }
  const requestedSession = pinnedTarget?.sessionId || selectedSid || '';
  const focusDispatch = pinnedTarget?.dispatchId || (!pinnedTarget && selectedRow &&
    state.sessions?.some(s => s !== selectedRow && s.session_id === requestedSession)
    ? selectedRow.dispatch_ids?.[0] : '') || '';
  let sentRefresh = false;
  try {
    let data: unknown;
    if (isWebMode) {
      const params = new URLSearchParams({last_fingerprint: lastFingerprint, query: searchQuery,
        session_id: requestedSession, dispatch_id: focusDispatch, limit:allHistory ? '15' : '50',
        page:String(historyPage), scope:allHistory ? 'all' : 'current'});
      if (selectedKey) params.set('preview', '1');
      if (state.supports_task_paging) {
        params.set('deck_page', String(deckPage));
        for (const [key,value] of Object.entries(paging)) params.set(key,value);
      }
      const deckConversation = historyConversation || (viewedConversation ?? (searchQuery ? state.conversation_id : undefined));
      if (deckConversation != null) params.set('conversation_id', deckConversation);
      const resp = await fetch('/api/state?' + params, { cache: 'no-store', signal: AbortSignal.timeout(15000) });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      data = await resp.json();
    } else if (app) {
      if (!connected) await connectHost();
      if (!connected || epoch !== stateEpoch) return;
      sentRefresh = refreshExecutors;
      refreshExecutors = false;
      const res = await app.callServerTool({
        name: 'get_codex_state',
        arguments: {
          ...(conversation ? (preferOwner ? {overview_owner: conversation} : {conversation_id: conversation}) : {}),
          ...(hostConversation && hostCatalogCwd ? {cwd: hostCatalogCwd} : {}),
          ...(state.supports_history_previews && selectedKey ? {preview_history:true} : {}),
          last_fingerprint: check ? '' : lastFingerprint, all_history: allHistory, query: searchQuery, refresh_executors: sentRefresh,
          limit: allHistory ? 15 : 50, include_conversation_tasks: true,
          ...(state.supports_session_detail ? {history_page:historyPage} : {}),
          ...(state.supports_task_paging ? {deck_page:deckPage, ...paging} : {}),
          ...(browseOwner && allHistory && state.supports_session_detail ? {browse_owner:browseOwner} : {}),
          session_id: requestedSession,
          dispatch_id: check ? pendingId : focusDispatch,
        },
      });
      if (res.isError) throw new Error('Tool error');
      data = res.structuredContent;
    }
    if (epoch !== stateEpoch) return;
    if (!isDashboardState(data)) throw new Error('Invalid dashboard state');
    if (data.runtime) releasePanel?.runtime(data.runtime);
    if (!savingLanguage && localeAtRequest === languageRevision && (data.language === 'en' || data.language === 'zh-CN')) {
      displayLanguage(data.language);
    }
    let next = data;
    if (check) {
      if (data.changed === false || data.conversation_id !== check.conversation) throw new Error(tr("缺少本对话的派单状态"));
      choiceChecks.delete(pendingId);
      const started = data.sessions?.some(s => matchesDispatch(s, pendingId));
      if (started) {
        dispatchedChoices.add(pendingId);
        if (check.error && data.pending_choice) deferredDispatch = data.pending_choice.dispatch_id;
        if (check.focusOnStart && !pinnedTarget) next = {...data, focus_dispatch_id:pendingId};
      } else if (check.error !== undefined) {
        if (data.pending_choice?.dispatch_id === pendingId) choiceError = check.error;
        if (pinnedTarget?.dispatchId === pendingId) pinnedTarget = null;
      }
    }
    quietPolls = data.changed === false ? Math.min(6, quietPolls + 1) : 0;
    applyIncoming(next, check?.focusOnStart === false);
    if (epoch === stateEpoch && data.changed !== false) afterSync?.();
    if (next.detail_deferred) {
      const row = state.sessions?.find(s => rowKey(s) === selectedKey && s.history_preview);
      if (row) void loadSelectedDetail(row);
    } else if (selectedKey !== requestedRow && state.sessions?.some(s => rowKey(s) === selectedKey && s.history_preview)) {
      window.setTimeout(() => { if (epoch === stateEpoch) void pollNow(); }, 0);
    }
    setLiveBadge(true, "实时同步");
  } catch {
    if (sentRefresh) refreshExecutors = true;
    if (epoch === stateEpoch) {
      setLiveBadge(false, "重连中");
      if (state.supports_task_paging && !pageFailed) {pageFailed = true; render();}
    }
  } finally {
    if (pollInFlight === epoch) { pollInFlight = null; schedulePoll(); if (receiptDirty) requestReceiptRefresh(); }
  }
}

function syncFollowUi(): void {
  const btn = document.getElementById('follow-btn');
  if (!btn) return;
  btn.setAttribute('aria-pressed', String(autoFollow));
}

let languageRevision = 0;
let savingLanguage = false;
let translateShell: ReturnType<typeof bindShell>;

function displayLanguage(next: Language): void {
  if (next === language) return;
  translateShell(next);
  syncHistoryScopes();
  render();
  applyTheme(document.documentElement.dataset.theme);
  const labelKey = document.documentElement.dataset.syncLabelKey;
  if (labelKey) document.documentElement.dataset.syncLabel = tr(labelKey);
  const badge = document.getElementById('live-text');
  if (badge?.dataset.label) badge.textContent = tr(badge.dataset.label);
  releasePanel?.redraw();
}

async function chooseLanguage(next: Language): Promise<void> {
  const dialog = document.getElementById('language-dialog') as HTMLDialogElement;
  if (savingLanguage) return;
  if (next === language) { dialog.close(); return; }
  if (demoMode) {
    state.language = next;
    displayLanguage(next);
    dialog.close();
    return;
  }
  languageRevision++;
  savingLanguage = true;
  const error = document.getElementById('language-error')!;
  error.textContent = '';
  try {
    let saved;
    if (isWebMode) {
      const response = await fetch('/api/language', {method:'POST',
        headers:{'Content-Type':'application/json', 'X-Monitor-Action':'language'},
        body:JSON.stringify({language:next})});
      if (response.ok) saved = await response.json();
    } else if (app && connected) {
      const response = await app.callServerTool({name:'set_monitor_language', arguments:{language:next}});
      if (!response.isError) saved = response.structuredContent;
    }
    if (saved?.language !== next) throw Error();
    displayLanguage(next);
    dialog.close();
  } catch {
    error.textContent = tr('保存语言失败，请重试。');
  } finally {
    savingLanguage = false;
    languageRevision++;
  }
}

function wireLanguage(): void {
  translateShell = bindShell();
  const dialog = document.getElementById('language-dialog') as HTMLDialogElement;
  if (!dialog) return;
  const options = dialog.querySelectorAll<HTMLButtonElement>('[data-language]');
  for (const opener of document.querySelectorAll<HTMLButtonElement>('[data-open-language]')) {
    opener.onclick = () => {
      document.getElementById('language-error')!.textContent = '';
      for (const button of options) button.setAttribute('aria-pressed', String(button.dataset.language === language));
      if (!dialog.open) dialog.showModal();
      dialog.querySelector<HTMLButtonElement>('[aria-pressed="true"]')?.focus();
    };
  }
  for (const button of options) button.onclick = () => void chooseLanguage(button.dataset.language as Language);
}

function wireOverflowMenu(): void {
  const toggle = document.getElementById('more-btn') as HTMLButtonElement | null;
  const menu = document.getElementById('more-menu');
  if (!toggle || !menu) return;
  const items = () => Array.from(menu.querySelectorAll<HTMLButtonElement>('button:not([hidden]):not(:disabled)')).filter(b => b.getClientRects().length);
  function close(returnFocus = false) {
    menu!.hidden = true;
    toggle!.setAttribute('aria-expanded', 'false');
    if (returnFocus) toggle!.focus();
  }
  function sizeMenu() {
    if (!menu!.hidden) menu!.style.setProperty('--menu-inset', Math.ceil(menu!.getBoundingClientRect().top + 8) + 'px');
  }
  function open(last = false) {
    menu!.hidden = false;
    toggle!.setAttribute('aria-expanded', 'true');
    sizeMenu();
    items().at(last ? -1 : 0)?.focus();
  }
  window.addEventListener('resize', sizeMenu);
  toggle.onclick = () => menu.hidden ? open() : close(true);
  toggle.onkeydown = event => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      open(event.key === 'ArrowUp');
    }
  };
  menu.addEventListener('keydown', event => {
    if (event.key === 'Escape') { event.preventDefault(); close(true); return; }
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      const row = document.activeElement?.closest('.more-pair');
      if (row) {
        const pair = items().filter(item => row.contains(item));
        if (pair.length === 2) {
          event.preventDefault();
          pair[event.key === 'ArrowLeft' ? 0 : 1].focus();
        }
      }
      return;
    }
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const buttons = items();
    if (!buttons.length) return;
    const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length-1
      : (index + (event.key === 'ArrowUp' ? -1 : 1) + buttons.length) % buttons.length;
    buttons[next].focus();
  });
  menu.addEventListener('click', event => {
    const button = (event.target as Element).closest<HTMLButtonElement>('button');
    if (!button || button.hidden) return;
    close(true);
    // A check can disable its own button before this click bubbles up.
    if (button.disabled) return;
    if (button.id === 'access-entry') {
      if (!demoMode) void showAccess(language==='en',async data=>{
        const result=isWebMode ? await (await fetch('/api/session-access',{method:'POST',
          headers:{'Content-Type':'application/json','X-Monitor-Action':'session-access'},body:JSON.stringify(data)})).json() :
          (await app!.callServerTool({name:'control_session_access',arguments:{data}})).structuredContent;
        if (!result?.host || !result?.worker) throw Error(String(result?.error || result?.code || 'access_unavailable'));
        return result;
      });
      return;
    }
    if (button.id === 'native-entry') { openNativeSessions(); return; }
    if (button.id === 'inspection-entry') { openInspection(); return; }
    if (button.id === 'menu-detect') {
      refreshExecutors = true; lastFingerprint = ''; void pollNow();
    } else if (button.dataset.target) {
      document.getElementById(button.dataset.target)?.click();
    }
  });
  const clickedOutside = (event: Event) => {
    if (!menu.hidden && !menu.contains(event.target as Node) && !toggle.contains(event.target as Node)) close();
  };
  document.addEventListener('pointerdown', clickedOutside);
  document.addEventListener('focusin', clickedOutside);
  matchMedia('(max-width: 780px)').addEventListener('change', () => close());
}


function modelOptions(): HTMLButtonElement[] {
  return Array.from(document.getElementById('model-options')!.querySelectorAll<HTMLButtonElement>('[role="option"]'));
}

function setModelListOpen(open: boolean, focusIndex?: number): void {
  const trigger = document.getElementById('model-picker-btn')!;
  togglePicker(trigger, document.getElementById('model-options')!, open);
  if (focusIndex !== undefined) modelOptions().at(focusIndex)?.focus();
}

function syncModelSelection(saved: string): void {
  for (const option of modelOptions()) {
    option.setAttribute('aria-selected', String(option.dataset.model === saved));
  }
}

type ModelEdits = {policy?: NonNullable<DashboardState['codex_model_policy']>; model?: string; effort?: string; allow_subagents?: boolean};
let modelDraft: ModelEdits = {};
let toolbarModelExecutor: Executor = 'codex';
let dialogModelExecutor: Executor = 'codex';
let dialogGlobalDefaults = false;
let openModelSettingsFn: ((executor: Executor, pending?: string, empty?: boolean, globalDefaults?: boolean) => void) | null = null;
type DispatchPolicy = 'proactive' | 'on-demand';
type DefaultsDraft = { dispatch_policy?: DispatchPolicy; codex_transport?: CodexTransport; default_executor?: 'ask' | Executor; workspace_mode?: WorkspaceMode; codex_speed?: CodexSpeed;
  codex_auto_read?: boolean; dsh_receipt?: 'normal'|'silent'; receipt_revision?: number };
let defaultsDraft: DefaultsDraft = {};

function emptyModelExecutors(): Executor[] {
  if (!app || state.pending_choice) return [];
  if (!state.new_chat_defaults && (!state.conversation_id || state.sessions?.length || state.route_executor
      || state.conversation_id !== (panelConversation() || state.conversation_id))) return [];
  return (['codex', 'dsh'] as const).filter(key => state.executors?.[key].available && settingsFor(key).policy);
}

function settingsFor(executor: Executor, useGlobal = false) {
  if (useGlobal && state.global_defaults) {
    const g = state.global_defaults[executor];
    if (executor === 'dsh') {
      const dg = state.global_defaults.dsh;
      return {policy: dg.policy, model: dg.model, effort: dg.effort, allow_subagents: dg.allow_subagents ?? true, managed: false, requested: null};
    }
    return {policy: g.policy, model: g.model, effort: g.effort, allow_subagents: true, managed: !!state.model_policy_managed, requested: null};
  }
  if (executor === 'dsh') return {policy: state.dsh_model_policy, model: state.default_dsh_model,
    effort: state.next_dsh_effort, allow_subagents: state.dsh_allow_subagents ?? true, managed: false, requested: null};
  const requested = state.pending_choice?.requested_codex_model;
  return {policy: state.codex_model_policy, model: requested || state.default_codex_model,
    effort: requested ? state.pending_choice?.effort : state.next_codex_effort,
    allow_subagents: true, managed: !!state.model_policy_managed, requested};
}

function editedModelSettings() {
  const saved = settingsFor(dialogModelExecutor, dialogGlobalDefaults);
  const policy = saved.managed ? saved.policy : modelDraft.policy ?? saved.policy;
  const input = document.getElementById('model-id') as HTMLInputElement;
  const typing = policy === 'allow_override' && !document.getElementById('model-manual')!.hidden
    && input.value !== input.defaultValue;
  const model = typing ? input.value.trim() : modelDraft.model ?? saved.model ?? '';
  const configured = catalogModels.find(item => item.configured);
  const requested = saved.requested;
  const effective = requested || (policy === 'allow_override' && model);
  const row = effective ? catalogModels.find(item => item.model === effective) : configured;
  let effort = modelDraft.effort ?? saved.effort ?? '';
  const changed = policy !== saved.policy || policy === 'allow_override' && model !== (saved.model || '');
  const advanced = dialogModelExecutor === 'codex' && ['max', 'ultra', 'persistent'].includes(effort);
  if ((changed || requested || advanced) && row?.efforts?.length && !row.efforts.includes(effort)) effort = '';
  if (changed && !row && advanced) effort = '';
  const allow_subagents = dialogModelExecutor === 'dsh' ? (modelDraft.allow_subagents ?? saved.allow_subagents) : true;
  return {policy, model, effort, allow_subagents, row, configured};
}

function editModelSettings(changes: ModelEdits): void {
  const saved = settingsFor(dialogModelExecutor, dialogGlobalDefaults);
  Object.assign(modelDraft, changes);
  if (modelDraft.policy === saved.policy) delete modelDraft.policy;
  if (modelDraft.model === (saved.model || '')) delete modelDraft.model;
  if (modelDraft.effort === (saved.effort || '')) delete modelDraft.effort;
  if (modelDraft.allow_subagents === saved.allow_subagents) delete modelDraft.allow_subagents;
  modelError = '';
  syncModelSettings(true);
}

function syncModelSettings(available: boolean): void {
  const trigger = document.getElementById('model-settings-btn') as HTMLButtonElement;
  const dialog = document.getElementById('model-settings') as HTMLDialogElement;
  const toolbar = settingsFor(toolbarModelExecutor);
  const enabled = toolbar.policy === 'allow_override';
  const preset = enabled ? toolbar.model || '' : '';
  const label = preset || (enabled ? tr("自定义") : tr("跟随配置"));
  const effortLabel = toolbar.effort || tr("智能分档");
  trigger.hidden = !available;
  trigger.dataset.executor = toolbarModelExecutor;
  trigger.classList.toggle('has-preset', !!preset);
  trigger.classList.toggle('follows-config', toolbar.policy === 'inherit_only');
  trigger.classList.toggle('has-effort', !!toolbar.effort);
  trigger.title = tr("当前对话的 {0} 模型：{1}，思考强度：{2}", executorLabel(toolbarModelExecutor), label, effortLabel);
  trigger.setAttribute('aria-label', trigger.title);
  document.getElementById('model-entry-brand')!.textContent = executorLabel(toolbarModelExecutor) + ' ';
  document.getElementById('model-entry-value')!.textContent = label;
  document.getElementById('model-entry-effort')!.textContent = effortLabel;
  const peerTrigger = document.getElementById('peer-model-settings-btn') as HTMLButtonElement | null;
  if (peerTrigger) {
    const peer: Executor = toolbarModelExecutor === 'codex' ? 'dsh' : 'codex';
    const peerSettings = settingsFor(peer);
    const showPeer = available && !!state.executors?.[peer]?.available && !!peerSettings.policy;
    const peerEnabled = peerSettings.policy === 'allow_override';
    const peerPreset = peerEnabled ? peerSettings.model || '' : '';
    const peerLabel = peerPreset || (peerEnabled ? tr("自定义") : tr("跟随配置"));
    const peerEffort = peerSettings.effort || tr("智能分档");
    peerTrigger.hidden = !showPeer;
    peerTrigger.dataset.executor = peer;
    peerTrigger.classList.toggle('has-preset', !!peerPreset);
    peerTrigger.classList.toggle('follows-config', peerSettings.policy === 'inherit_only');
    peerTrigger.classList.toggle('has-effort', !!peerSettings.effort);
    peerTrigger.title = tr("当前对话的 {0} 模型：{1}，思考强度：{2}", executorLabel(peer), peerLabel, peerEffort);
    peerTrigger.setAttribute('aria-label', peerTrigger.title);
    const peerBrand = document.getElementById('peer-model-entry-brand');
    const peerVal = document.getElementById('peer-model-entry-value');
    const peerEff = document.getElementById('peer-model-entry-effort');
    if (peerBrand) peerBrand.textContent = executorLabel(peer) + ' ';
    if (peerVal) peerVal.textContent = peerLabel;
    if (peerEff) peerEff.textContent = peerEffort;
  }
  if (!dialog.open) return;
  const fromChoice = dialog.dataset.pending;
  const isGlobal = dialogGlobalDefaults || !!state.new_chat_defaults;
  const valid = dialogGlobalDefaults ? !!state.executors?.[dialogModelExecutor]?.available
    : fromChoice ? fromChoice === state.pending_choice?.dispatch_id && state.executors?.[dialogModelExecutor].available
    : dialog.dataset.empty === 'true' ? emptyModelExecutors().includes(dialogModelExecutor)
    : available && (dialogModelExecutor === toolbarModelExecutor
      || (!!state.executors?.[dialogModelExecutor]?.available && !!settingsFor(dialogModelExecutor).policy));
  if (!valid || dialog.dataset.conversation !== (state.conversation_id || '')) { dialog.close(); return; }
  const saved = settingsFor(dialogModelExecutor, dialogGlobalDefaults);
  const edit = editedModelSettings();
  dialog.toggleAttribute('data-global',isGlobal);
  document.getElementById('model-scope')!.textContent = saved.requested ? tr("仅本单生效") :
    isGlobal ? tr('此页单独保存') : tr('仅当前对话生效');
  dialog.querySelector<HTMLButtonElement>('.pv-back')!.hidden = !isGlobal && !fromChoice;
  document.getElementById('model-title')!.textContent = isGlobal
    ? tr("新对话的 {0} 默认模型", executorLabel(dialogModelExecutor)) : tr("{0} 模型", executorLabel(dialogModelExecutor));
  document.getElementById('model-preset-label')!.textContent = saved.requested ? tr("本单指定模型") : tr("默认模型");
  for (const id of ['model-preset-label', 'effort-title', 'next-effort', 'dsh-subagent-title']) {
    const field = document.getElementById(id);
    if (field) field.title = saved.requested ? tr("仅本单生效")
      : isGlobal ? tr("新对话的默认模型") : tr("仅当前对话生效");
  }
  const subSection = document.getElementById('dsh-subagent-section');
  const subToggle = document.getElementById('dsh-allow-subagents') as HTMLButtonElement | null;
  if (subSection && subToggle) {
    subSection.hidden = dialogModelExecutor !== 'dsh';
    subToggle.disabled = choiceBusy;
    subToggle.setAttribute('aria-checked', String(edit.allow_subagents));
    const subState = document.getElementById('dsh-subagent-state');
    if (subState) subState.textContent = edit.allow_subagents ? tr("开") : tr("关");
  }
  const custom = edit.policy === 'allow_override';
  for (const button of dialog.querySelectorAll<HTMLButtonElement>('[data-model-policy]')) {
    button.setAttribute('aria-pressed', String(button.dataset.modelPolicy === edit.policy));
    button.disabled = !!saved.managed || !!saved.requested || choiceBusy;
    button.setAttribute('aria-disabled', String(button.disabled || choiceBusy));
  }
  document.getElementById('model-managed')!.hidden = !saved.managed;
  const manualToggle = document.getElementById('model-manual-toggle') as HTMLButtonElement;
  manualToggle.hidden = !custom || !!saved.requested;
  manualToggle.disabled = choiceBusy;
  (document.getElementById('model-id') as HTMLInputElement).disabled = choiceBusy;
  if (!custom) {
    setModelListOpen(false);
    toggleManualModel(false);
  }
  syncModelSelection(edit.model);
  const status = document.getElementById('model-status')!;
  (document.getElementById('model-confirm') as HTMLButtonElement).disabled = choiceBusy;
  status.textContent = choiceBusy ? tr("正在保存…") : modelError;
  status.hidden = !status.textContent;
  syncEffortOptions();
  if (!dialog.dataset.queried) {
    dialog.dataset.queried = '1';
    void loadModelOptions(dialog);
  }
}

type CatalogModel = {model: string; efforts?: string[]; configured?: boolean};
const demoCatalog: Record<Executor, CatalogModel[]> = {
  codex: [{model: 'gpt-6.2-astra', efforts: ['low', 'medium', 'high', 'xhigh'], configured: true}],
  dsh: [
    {model: 'deepseek/deepseek-chat', efforts: ['medium', 'high'], configured: true},
    {model: 'deepseek/deepseek-reasoner', efforts: ['medium', 'high']},
  ],
};
let catalogModels: CatalogModel[] = [];
let unlistedConfiguredModel = '';
function syncEffortOptions(): void {
  const {policy, model, effort, row, configured} = editedModelSettings();
  const enabled = policy === 'allow_override';
  const preset = enabled && model;
  const picker = document.getElementById('model-picker-btn') as HTMLButtonElement;
  const requested = settingsFor(dialogModelExecutor, dialogGlobalDefaults).requested;
  picker.disabled = !!requested || !enabled || choiceBusy || !catalogModels.length;
  picker.setAttribute('aria-disabled', String(picker.disabled));
  document.getElementById('model-picker-value')!.textContent = preset
    || (enabled ? tr("选择模型") : configured?.model || unlistedConfiguredModel || tr("{0} 默认模型", executorLabel(dialogModelExecutor)));
  const trigger = document.getElementById('next-effort') as HTMLButtonElement | null;
  if (!trigger) return;
  const options = document.getElementById('effort-options')!;
  let hasLevels = false;
  for (const button of options.querySelectorAll<HTMLButtonElement>('[data-effort]')) {
    const level = button.dataset.effort!;
    button.hidden = !!level && !row?.efforts?.includes(level);
    hasLevels ||= !!level && !button.hidden;
    button.setAttribute('aria-pressed', String(level === effort));
    button.disabled = choiceBusy;
  }
  trigger.disabled = !hasLevels && !effort;
  trigger.setAttribute('aria-disabled', String(trigger.disabled || choiceBusy));
  document.getElementById('effort-value')!.textContent = effort || tr("智能分档");
  const hint = document.getElementById('effort-model')!;
  if (hasLevels) hint.textContent = requested ? tr("仅本单生效") : '';
  else if (unlistedConfiguredModel && (requested || preset || unlistedConfiguredModel) === unlistedConfiguredModel)
    hint.textContent = tr("当前 Codex CLI 未列出此模型，请检查 CLI 版本和路径。");
  else hint.textContent = tr("当前模型的可选档位暂不可用");
}

function appendModelOptions(models: CatalogModel[]): void {
  const options = document.getElementById('model-options')!;
  for (const row of models) {
    const option = document.createElement('button');
    option.type = 'button';
    option.tabIndex = -1;
    option.setAttribute('role', 'option');
    option.dataset.model = row.model;
    option.textContent = row.model;
    option.title = row.model;
    options.append(option);
  }
  syncModelSelection(editedModelSettings().model);
}

function toggleManualModel(open: boolean): void {
  const form = document.getElementById('model-manual')!;
  if (open && form.hidden) {
    const input = document.getElementById('model-id') as HTMLInputElement;
    input.defaultValue = input.value = editedModelSettings().model;
    input.placeholder = input.value ? tr("留空可清除默认模型") : tr("输入模型 ID");
    input.setAttribute('aria-invalid', 'false');
  }
  form.hidden = !open;
  const toggle = document.getElementById('model-manual-toggle')!;
  toggle.setAttribute('aria-expanded', String(open));
  toggle.textContent = open ? tr("从列表选择") : tr("输入模型 ID");
}

let catalogRequest = 0;
async function loadModelOptions(dialog: HTMLDialogElement): Promise<void> {
  if (!app && !demoMode) return;
  const request = ++catalogRequest;
  const conversation = state.conversation_id;
  const status = document.getElementById('catalog-status')!;
  catalogModels = [];
  unlistedConfiguredModel = '';
  setModelListOpen(false);
  syncEffortOptions();
  document.getElementById('model-options')!.replaceChildren();
  status.textContent = tr("正在加载模型…");
  const current = () => dialog.open && request === catalogRequest && state.conversation_id === conversation;
  try {
    const cwd = state.pending_choice?.cwd || (conversation === hostConversation ? hostCatalogCwd : '');
    const reply = !demoMode && app ? await app.callServerTool({name: dialogModelExecutor === 'dsh' ? 'list_dsh_models' : 'list_codex_models',
      arguments: {conversation_id: conversation || '', ...(cwd ? {cwd} : {})}}) : undefined;
    if (!current()) return;
    const catalog = reply?.structuredContent as {models?: unknown; unlistedConfiguredModel?: unknown} | undefined;
    const models = demoMode ? demoCatalog[dialogModelExecutor] : catalog?.models;
    const rows = Array.isArray(models) ? models.filter((row): row is CatalogModel => typeof row?.model === 'string' && !!row.model) : [];
    if (!reply?.isError && dialogModelExecutor === 'codex' && typeof catalog?.unlistedConfiguredModel === 'string') {
      unlistedConfiguredModel = catalog.unlistedConfiguredModel;
      syncEffortOptions();
    }
    if (reply?.isError || !rows.length) throw new Error();
    if (dialogModelExecutor === 'dsh') {
      const levels = document.getElementById('effort-options')!;
      for (const level of new Set(rows.flatMap(row => row.efforts || []))) {
        if (Array.from(levels.querySelectorAll<HTMLElement>('[data-effort]')).some(b => b.dataset.effort === level)) continue;
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.effort = level;
        button.dataset.nativeEffort = '';
        button.textContent = level;
        if (level === 'off') levels.querySelector('[data-effort=""]')!.after(button);
        else levels.append(button);
      }
    }
    catalogModels = rows;
    syncEffortOptions();
    appendModelOptions(rows);
    status.textContent = '';
  } catch {
    if (!current()) return;
    status.textContent = tr("模型目录暂不可用");
    if (!settingsFor(dialogModelExecutor, dialogGlobalDefaults).requested && editedModelSettings().policy === 'allow_override') toggleManualModel(true);
  }
}

function wireModelSettings(): void {
  const trigger = document.getElementById('model-settings-btn');
  const dialog = document.getElementById('model-settings') as HTMLDialogElement | null;
  if (!trigger || !dialog) return;
  const picker = document.getElementById('model-picker')!;
  const pickerButton = document.getElementById('model-picker-btn')!;
  const list = document.getElementById('model-options')!;
  const input = document.getElementById('model-id') as HTMLInputElement;
  const effortButton = document.getElementById('choice-effort');

  const effort = document.getElementById('next-effort') as HTMLButtonElement | null;
  const effortOptions = document.getElementById('effort-options');
  const setEffortOpen = (open: boolean) => {
    if (!effort || !effortOptions) return;
    togglePicker(effort, effortOptions, open);
  };
  if (effort && effortOptions) {
    effort.onclick = () => {
      if (choiceBusy) return;
      setEffortOpen(effortOptions.hidden);
      if (!effortOptions.hidden) effortOptions.querySelector<HTMLElement>('[aria-pressed="true"]:not([hidden])')?.focus();
    };
    effortOptions.onclick = event => {
      const option = (event.target as Element).closest<HTMLButtonElement>('button[data-effort]');
      if (!option || option.disabled || option.hidden || choiceBusy) return;
      setEffortOpen(false);
      effort.focus();
      editModelSettings({effort: option.dataset.effort!});
    };
    const picker = document.getElementById('effort-picker')!;
    picker.onkeydown = event => {
      if (event.key === 'Escape' && !effortOptions.hidden) {
        event.preventDefault();
        event.stopPropagation();
        setEffortOpen(false);
        effort.focus();
      }
    };
    const closeEffortOutside = (event: Event) => {
      if (!effortOptions.hidden && !effort.contains(event.target as Node) && !effortOptions.contains(event.target as Node)) setEffortOpen(false);
    };
    document.addEventListener('pointerdown', closeEffortOutside);
    dialog.addEventListener('focusin', closeEffortOutside);
  }
  const settingsBody = document.getElementById('model-settings-body')!;
  const alignMenus = () => {
    if (!dialog.open) return;
    const bounds = settingsBody.getBoundingClientRect();
    const align = (button: HTMLElement, menu: HTMLElement) => {
      if (menu.hidden) return;
      const anchor = button.getBoundingClientRect();
      if (anchor.bottom <= bounds.top || anchor.top >= bounds.bottom) togglePicker(button, menu, false);
      else positionPicker(button, menu);
    };
    align(pickerButton, list);
    if (effort && effortOptions) align(effort, effortOptions);
  };
  window.addEventListener('resize', alignMenus);
  settingsBody.addEventListener('scroll', alignMenus);
  const openSettings = (executor: Executor, pending = '', empty = false, globalDefaults = false) => {
    if (choiceBusy || (!globalDefaults && (empty ? !emptyModelExecutors().includes(executor) : !state.conversation_id))) return;
    dialogGlobalDefaults = globalDefaults || !!state.new_chat_defaults;
    dialog.dataset.empty = String(empty);
    dialogModelExecutor = executor;
    dialog.dataset.executor = executor;
    dialog.dataset.pending = globalDefaults ? '' : (pending || (executor === 'codex' && state.pending_choice?.requested_codex_model
      ? state.pending_choice.dispatch_id : ''));
    catalogModels = [];
    unlistedConfiguredModel = '';
    const levels = document.getElementById('effort-options');
    levels?.querySelectorAll('[data-native-effort]').forEach(button => button.remove());
    modelDraft = {};
    delete dialog.dataset.queried;
    dialog.dataset.conversation = state.conversation_id || '';
    setEffortOpen(false);
    toggleManualModel(false);
    setModelListOpen(false);
    modelError = '';
    dialog.showModal();
    syncModelSettings(true);
  };
  openModelSettingsFn = openSettings;
  document.getElementById('empty-model-actions')?.addEventListener('click', event => {
    const executor = (event.target as Element).closest<HTMLElement>('[data-empty-model]')?.dataset.emptyModel;
    if (executor === 'codex' || executor === 'dsh') openSettings(executor, '', true);
  });
  trigger.onclick = () => { if (!trigger.hidden) openSettings(toolbarModelExecutor); };
  const peerTrigger = document.getElementById('peer-model-settings-btn') as HTMLButtonElement | null;
  if (peerTrigger) peerTrigger.onclick = () => {
    const peer = peerTrigger.dataset.executor;
    if (!peerTrigger.hidden && (peer === 'codex' || peer === 'dsh')) openSettings(peer);
  };
  if (effortButton) effortButton.onclick = () => openSettings('codex', state.pending_choice?.dispatch_id);
  const dshChoice = document.getElementById('choice-dsh-settings');
  if (dshChoice) dshChoice.onclick = () => openSettings('dsh', state.pending_choice?.dispatch_id);
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    catalogRequest++;
    modelDraft = {};
    modelError = '';
    setModelListOpen(false);
    setEffortOpen(false);
  });
  document.getElementById('model-policy')!.addEventListener('click', event => {
    const button = (event.target as Element).closest<HTMLButtonElement>('[data-model-policy]');
    const policy = button?.dataset.modelPolicy;
    if ((policy === 'inherit_only' || policy === 'allow_override') && !button?.disabled && !choiceBusy) editModelSettings({policy});
  });
  const openList = (fromEnd = false) => {
    if (choiceBusy) return;
    const selected = modelOptions().findIndex(option => option.dataset.model === editedModelSettings().model);
    setModelListOpen(true, selected >= 0 ? selected : fromEnd ? -1 : 0);
  };
  pickerButton.onclick = () => { if (list.hidden) openList(); else setModelListOpen(false); };
  pickerButton.onkeydown = event => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    event.stopPropagation();
    openList(event.key === 'ArrowUp');
  };
  picker.addEventListener('keydown', event => {
    if (list.hidden || !['Escape', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.key === 'Escape') {
      setModelListOpen(false);
      pickerButton.focus();
      return;
    }
    const options = modelOptions();
    const index = options.indexOf(document.activeElement as HTMLButtonElement);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1
      : Math.max(0, Math.min(options.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1)));
    options[next]?.focus();
  });
  const selectModel = (model: string) => {
    if (choiceBusy) return;
    setModelListOpen(false);
    pickerButton.focus();
    editModelSettings({model});
  };
  list.addEventListener('click', event => {
    const option = (event.target as Element).closest<HTMLButtonElement>('[role="option"]');
    if (option?.dataset.model !== undefined) selectModel(option.dataset.model);
  });
  const closeListOutside = (event: Event) => {
    if (!list.hidden && !picker.contains(event.target as Node)) setModelListOpen(false);
  };
  document.addEventListener('pointerdown', closeListOutside);
  dialog.addEventListener('focusin', closeListOutside);
  document.getElementById('model-manual-toggle')!.onclick = () => {
    if (choiceBusy) return;
    const open = document.getElementById('model-manual')!.hidden;
    toggleManualModel(open);
    modelError = '';
    syncModelSettings(true);
    if (open) input.focus();
  };
  input.oninput = () => {
    input.setAttribute('aria-invalid', 'false');
    modelError = '';
    syncModelSettings(true);
  };
  const manualForm = document.getElementById('model-manual') as HTMLFormElement;
  const confirm = document.getElementById('model-confirm') as HTMLButtonElement;
  manualForm.onsubmit = event => {
    event.preventDefault();
    confirm.focus();
  };
  const subToggle = document.getElementById('dsh-allow-subagents') as HTMLButtonElement | null;
  if (subToggle) {
    subToggle.onclick = () => {
      if (choiceBusy || dialogModelExecutor !== 'dsh') return;
      editModelSettings({allow_subagents: !editedModelSettings().allow_subagents});
    };
  }
  confirm.onclick = async () => {
    if (choiceBusy) return;
    if (!manualForm.hidden && input.value !== input.defaultValue) {
      const model = input.value.replace(/^ +| +$/g, '');
      if (model && !/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$/.test(model)) {
        modelError = tr("模型 ID 须为 1–128 个字符，以英文字母或数字开头，仅支持字母、数字和 ._:/-");
        input.setAttribute('aria-invalid', 'true');
        input.focus();
        syncModelSettings(true);
        return;
      }
      modelDraft.model = model;
    }
    input.setAttribute('aria-invalid', 'false');
    const {policy, model, effort, allow_subagents} = editedModelSettings();
    if (demoMode) {
      if (dialogModelExecutor === 'dsh') {
        state.dsh_model_policy = policy;
        if (policy === 'allow_override') state.default_dsh_model = model;
        state.next_dsh_effort = effort;
        state.dsh_allow_subagents = allow_subagents;
      } else {
        state.codex_model_policy = policy;
        if (policy === 'allow_override') state.default_codex_model = model;
        state.next_codex_effort = effort;
      }
      dialog.close();
      render();
      return;
    }
    const saved = settingsFor(dialogModelExecutor, dialogGlobalDefaults);
    const changes: Record<string, unknown> = {};
    if (policy && policy !== saved.policy) changes.policy = policy;
    if (policy === 'allow_override' && model !== (saved.model || '')) changes.model = model;
    if (effort !== (saved.effort || '')) changes.effort = effort;
    if (dialogModelExecutor === 'dsh' && allow_subagents !== saved.allow_subagents) changes.allow_subagents = allow_subagents;
    const draft = modelDraft;
    const saveAsDefaults = dialogGlobalDefaults || !!state.new_chat_defaults;
    const tool = saveAsDefaults ? 'save_new_chat_models'
      : dialogModelExecutor === 'dsh' ? 'save_dsh_model_settings' : 'save_codex_model_settings';
    const args = saved.requested ? {dispatch_id: dialog.dataset.pending, effort}
      : saveAsDefaults ? {...changes, executor: dialogModelExecutor} : changes;
    if (!Object.keys(changes).length || await submitSetting(tool, args)) {
      if (dialog.open && draft === modelDraft) dialog.close();
    }
  };
}

function syncWorkspace(visible: boolean): void {
  const trigger = document.getElementById('workspace-btn') as HTMLButtonElement | null;
  const menu = document.querySelector<HTMLButtonElement>('[data-target="workspace-btn"]');
  const dialog = document.getElementById('workspace-dialog') as HTMLDialogElement | null;
  if (!trigger || !dialog || !menu) return;
  trigger.hidden = menu.hidden = !visible;
  if (!visible) {
    if (dialog.open) dialog.close();
    return;
  }
  const mode = state.workspace_mode;
  const label = mode === 'auto' ? tr("智能决定") : mode === 'in-place' ? tr("原地") : 'Worktree';
  trigger.disabled = menu.disabled = choiceBusy;
  trigger.title = tr("当前对话的工作区：{0}", label);
  trigger.setAttribute('aria-label', trigger.title);
  document.getElementById('workspace-current')!.textContent = label;
  document.getElementById('menu-workspace-value')!.textContent = label;
  if (!dialog.open) return;
  for (const btn of dialog.querySelectorAll<HTMLButtonElement>('[data-chat-ws]')) {
    btn.setAttribute('aria-pressed', String(btn.dataset.chatWs === mode));
    btn.disabled = choiceBusy;
  }
  const selected = dialog.querySelector('[data-chat-ws][aria-pressed=true] small');
  document.getElementById('workspace-description')!.textContent = selected?.textContent || '';
  const location=state.workspace_location, en=language==='en';
  const advanced=dialog.querySelector<HTMLDetailsElement>('#workspace-advanced')!;
  const parallel=dialog.querySelector<HTMLInputElement>('#parallel-writes')!;
  advanced.hidden=typeof location?.parallel_writes!=='boolean';
  if (!advanced.hidden) {
    parallel.checked=!!location?.parallel_writes;
    parallel.disabled=choiceBusy;
    advanced.querySelector('summary span')!.textContent=en?'Advanced · Shared writes':'高级设置 · 共享写入';
    advanced.querySelector('small')!.textContent=parallel.checked?(en?'On':'已开启'):(en?'Off':'已关闭');
    advanced.querySelector('label span')!.textContent=en?'Allow concurrent writes to the same worktree':'允许同一 Worktree 并行写入';
    advanced.querySelector('p')!.textContent=en?
      'Tasks can overwrite each other’s files or conflict in the Git staging area. Edit separate files. Applies to this chat when targeting or resuming an existing worktree. Both chats must opt in to share. New tasks from the source stay isolated.':
      '并行写入可能互相覆盖文件，或引发 Git 暂存区冲突。请分开编辑不同文件。仅对本对话指定或续接已有工作树生效，跨对话共享需双方开启。从源项目并发新派单仍会隔离。';
  }
  const section=document.getElementById('workspace-location')!;
  section.hidden=!location;
  if (location) {
    const signature=JSON.stringify([location,en,choiceBusy]);
    if(section.dataset.signature!==signature) {
      section.dataset.signature=signature;
      const path = (label: string, value: string) =>
        '<div class="location-path"><span>'+label+'</span><code dir="ltr">'+esc(value).replace(/[/\\]/g,'$&<wbr>')+'</code></div>';
      const current = location.enabled ? (en?'External':'外置') : (en?'Default':'默认');
      const folder = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M2 6V5a1.5 1.5 0 0 1 1.5-1.5H8l2 2h6.5A1.5 1.5 0 0 1 18 7v8a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 2 15Zm0 2h16"/></svg>';
      section.innerHTML='<summary>'+folder+'<span>'+(en?'New worktrees':'新工作树位置')+
        '</span><small>'+current+'</small></summary><div class="location-body">'+
        path(en?'External directory':'外置目录',location.root)+
        '<p>'+(en?'Deleting a file by delegation requires an external worktree and separate approval. Existing sessions and schedules stay in place.':
          '委托删除单个文件需使用外置工作树，并单独授权。已有会话和定时计划仍用原目录。')+'</p>'+
        '<button type="button" data-location="toggle">'+
        (location.enabled?(en?'Restore default location':'恢复默认位置'):(en?'Use external location':'改用外置目录'))+'</button>'+
        location.candidates.map(item=>'<section class="location-copy"><h3>'+
          (en?'Task ':'任务 ')+esc(item.dispatch_id)+'</h3>'+
          path(en?'Source worktree':'原工作树',item.directory)+
          (item.retry?'<p>'+(en?'Previous copy not activated. Retry keeps the copy below and uses a new folder.':
            '上次复制未完成。重试会保留下方副本，从原工作树复制到新目录。')+'</p>'+
            path(en?'Preserved copy':'保留的副本',item.target):'')+
          '<button type="button" data-location="copy" data-dispatch="'+esc(item.dispatch_id)+'">'+
          (item.retry?(en?'Retry copy':'重新复制'):(en?'Copy and use for new tasks':'复制并供新单使用'))+
          '</button></section>').join('')+'</div>';
      section.querySelectorAll('button').forEach(b=>b.disabled=choiceBusy);
    }
  }
  const status = document.getElementById('workspace-status')!;
  status.textContent = choiceBusy ? tr("正在保存…") : modelError;
  status.hidden = !status.textContent;
}

function wireWorkspaceDialog(): void {
  const trigger = document.getElementById('workspace-btn');
  const dialog = document.getElementById('workspace-dialog') as HTMLDialogElement | null;
  if (!trigger || !dialog) return;
  trigger.onclick = () => {
    if (trigger.hidden || choiceBusy || !state.conversation_id || !state.workspace_mode) return;
    modelError = '';
    dialog.dataset.conversation = state.conversation_id;
    dialog.showModal();
    syncWorkspace(true);
    dialog.querySelector('.workspace-scroll')!.scrollTop = 0;
  };
  dialog.addEventListener('click', async event => {
    const parallel=(event.target as Element).closest<HTMLInputElement>('#parallel-writes');
    if (parallel) {
      const enabled=parallel.checked;
      parallel.checked=!!state.workspace_location?.parallel_writes;
      if (dialog.open && !choiceBusy && dialog.dataset.conversation===state.conversation_id
          && typeof state.workspace_location?.parallel_writes==='boolean') {
        await submitSetting('save_workspace_mode',{workspace_mode:state.workspace_mode,parallel_writes:enabled});
      }
      return;
    }
    const action=(event.target as Element).closest<HTMLButtonElement>('[data-location]');
    if(action && dialog.open && dialog.dataset.conversation===state.conversation_id && !choiceBusy && state.workspace_location) {
      const copy=action.dataset.location==='copy';
      await submitSetting('save_workspace_mode',{workspace_mode:state.workspace_mode,external:copy||!state.workspace_location.enabled,
        ...(copy?{migrate_dispatch_id:action.dataset.dispatch}:{})});
      return;
    }
    const mode = (event.target as Element).closest<HTMLButtonElement>('[data-chat-ws]')?.dataset.chatWs;
    if (!mode || choiceBusy || !dialog.open || dialog.dataset.conversation !== state.conversation_id) return;
    if (mode === state.workspace_mode || await submitSetting('save_workspace_mode', {workspace_mode: mode})) {
      if (dialog.open && dialog.dataset.conversation === state.conversation_id) dialog.close();
    }
  });
}

function syncDefaultsDialog(): void {
  const dialog = document.getElementById('defaults-dialog') as HTMLDialogElement | null;
  if (!dialog || !dialog.open) return;
  const setNote = (id: string, text: string) => {
    const note = document.getElementById(id)!;
    if (note.textContent !== text) note.textContent = text;
  };
  const g = state.global_defaults;
  const available = (['dsh','codex'] as const).filter(key => state.executors?.[key]?.available);
  const curExec = defaultsDraft.default_executor ?? g?.default_executor ?? state.default_executor ?? 'ask';
  const curWs = defaultsDraft.workspace_mode ?? g?.workspace_mode ?? state.default_workspace_mode ?? 'worktree';
  const curSpeed = defaultsDraft.codex_speed ?? g?.codex?.speed ?? 'inherit';
  const policySection = document.getElementById('defaults-policy')!;
  policySection.hidden = !g?.dispatch_policy;
  if (g?.dispatch_policy) {
    const locked = g.dispatch_policy === 'unavailable';
    const policy = locked ? 'unavailable' : defaultsDraft.dispatch_policy ?? g.dispatch_policy;
    for (const btn of policySection.querySelectorAll<HTMLButtonElement>('[data-dispatch-policy]')) {
      btn.setAttribute('aria-pressed', String(btn.dataset.dispatchPolicy === policy));
      btn.disabled = choiceBusy || locked;
    }
    const notes = [policy === 'on-demand'
      ? tr("反重力直接处理常规任务。只有你明确要求 Codex 或 DSH 执行时才派单。")
      : tr("反重力会主动将编程、测试和评审等任务派给执行器。")];
    if (g.has_personal_rule) notes.push(tr("已启用的 AGENTS.local.md 个人派单规则优先。"));
    if (policy !== g.dispatch_policy) notes.push(tr("保存后请重新加载 Monitor，再新建对话。"));
    setNote('defaults-policy-note', locked ? tr("派单策略文件已被修改或无法读取。请检查 rules/monitor-on-demand.md。")
      : notes.join(language === 'en' ? ' ' : ''));
  }
  const transport = document.getElementById('defaults-transport');
  if (transport) transport.hidden = !g?.codex_transport;
  const currentTransport = defaultsDraft.codex_transport ?? g?.codex_transport;
  setNote('defaults-transport-detail', currentTransport === 'exec'
    ? tr('仅支持命令行的服务商可用 exec，运行中不支持插话。')
    : tr('默认方式支持运行中插话。'));
  for (const btn of dialog.querySelectorAll<HTMLButtonElement>('[data-codex-transport]')) {
    btn.setAttribute('aria-pressed', String(btn.dataset.codexTransport === currentTransport));
    btn.disabled = choiceBusy;
  }
  const autoRead = dialog.querySelector<HTMLButtonElement>('#codex-auto-read')!;
  document.getElementById('defaults-auto-read')!.hidden = typeof g?.codex_auto_read !== 'boolean';
  autoRead.setAttribute('aria-checked', String(defaultsDraft.codex_auto_read ?? g?.codex_auto_read ?? false));
  autoRead.disabled = choiceBusy || currentTransport !== 'app-server';
  setNote('auto-read-note', currentTransport === 'exec'
    ? tr('exec 下不可用，切回 app-server 可恢复原选择。')
    : tr('仅用于 app-server 新派单和续派。保留已有未读消息和手动标记。'));
  const section = document.getElementById('defaults-receipts');
  if (section) section.hidden = !g?.dsh_receipt;
  for(const b of dialog.querySelectorAll<HTMLButtonElement>('[data-default-receipt]')){
    b.setAttribute('aria-pressed',String(b.dataset.defaultReceipt===(defaultsDraft.dsh_receipt??g?.dsh_receipt)));
    b.disabled=choiceBusy;
  }
  for (const btn of dialog.querySelectorAll<HTMLButtonElement>('[data-default-exec]')) {
    const val = btn.dataset.defaultExec!;
    btn.setAttribute('aria-pressed', String(val === (available.length===1 && !defaultsDraft.default_executor ? available[0] : curExec)));
    btn.disabled = choiceBusy || (val !== 'ask' && !state.executors?.[val as Executor]?.available);
  }
  setNote('defaults-ws-note', curWs === 'auto' ? tr('项目空闲时原地编辑，并发写入时使用 Worktree。')
    : curWs === 'in-place' ? tr('直接修改当前项目中的文件。') : tr('在独立的 Git 工作副本中编辑。'));
  for (const btn of dialog.querySelectorAll<HTMLButtonElement>('[data-default-ws]')) {
    btn.setAttribute('aria-pressed', String(btn.dataset.defaultWs === curWs));
    btn.disabled = choiceBusy;
  }
  for (const btn of dialog.querySelectorAll<HTMLButtonElement>('[data-default-speed]')) {
    btn.setAttribute('aria-pressed', String(btn.dataset.defaultSpeed === curSpeed));
    btn.disabled = choiceBusy;
  }
  const formatSummary = (exec: Executor) => {
    const s = settingsFor(exec, true);
    const m = s.policy === 'allow_override' ? (s.model || tr("自定义")) : tr("跟随配置");
    const e = s.effort || tr("智能分档");
    return tr('{0}，思考强度：{1}',m,e);
  };
  const cs = document.getElementById('defaults-codex-summary');
  if (cs) cs.textContent = formatSummary('codex');
  const ds = document.getElementById('defaults-dsh-summary');
  if (ds) ds.textContent = formatSummary('dsh') + ' · '+(settingsFor('dsh',true).allow_subagents ? (language==='en'?'Subagents on':'允许子代理') : (language==='en'?'Subagents off':'禁用子代理'));
  const opt = state.dsh_defaults;
  const workspace = document.getElementById('defaults-workspace-summary')!;
  const wsButton = dialog.querySelector<HTMLButtonElement>('[data-dsh-options=global]')!;
  wsButton.disabled = !opt || choiceBusy;
  workspace.textContent = opt ? [opt.group==='existing'?tr('已选择现有工作区'):tr('使用项目文件夹'),
    opt.mode==='goal'?tr('长期目标')+' · '+tr('{0} 轮',opt.rounds):tr('普通任务')].join(' · ') : tr('Agent 模式与审查权限');
  const pending = Object.keys(defaultChanges()).filter(k=>k!=='receipt_revision').length;
  document.getElementById('defaults-pending')!.textContent = pending&&!modelError&&!choiceBusy?tr('待保存 {0} 项',pending):'';
  for (const btn of dialog.querySelectorAll<HTMLButtonElement>('[data-open-global-model]')) {
    const ex = btn.dataset.openGlobalModel as Executor;
    btn.hidden = !state.executors?.[ex]?.available;
    btn.disabled = choiceBusy;
  }
  const confirmBtn = document.getElementById('defaults-confirm') as HTMLButtonElement | null;
  if (confirmBtn) confirmBtn.disabled = choiceBusy;
  const status = document.getElementById('defaults-status');
  if (status) {
    status.textContent = choiceBusy ? tr("正在保存…") : modelError;
    status.hidden = !status.textContent;
  }
}

function defaultChanges(): Record<string, unknown> {
  const g = state.global_defaults;
  const savedExec = g?.default_executor ?? state.default_executor ?? 'ask';
  const savedWs = g?.workspace_mode ?? state.default_workspace_mode ?? 'worktree';
  const savedSpeed = g?.codex?.speed ?? 'inherit';
  const globalChanges: Record<string, unknown> = {};
  if (defaultsDraft.dispatch_policy && defaultsDraft.dispatch_policy !== g?.dispatch_policy) {
    globalChanges.dispatch_policy = defaultsDraft.dispatch_policy;
  }
  // Re-selecting the current environment value explicitly persists it across upgrades.
  if (defaultsDraft.codex_transport) globalChanges.codex_transport = defaultsDraft.codex_transport;
  if (defaultsDraft.codex_auto_read !== undefined && defaultsDraft.codex_auto_read !== g?.codex_auto_read) {
    globalChanges.codex_auto_read = defaultsDraft.codex_auto_read;
  }
  if(defaultsDraft.dsh_receipt && defaultsDraft.dsh_receipt!==g?.dsh_receipt){
    globalChanges.dsh_receipt=defaultsDraft.dsh_receipt;
    globalChanges.receipt_revision=defaultsDraft.receipt_revision;
  }
  if (defaultsDraft.default_executor && defaultsDraft.default_executor !== savedExec) {
    globalChanges.default_executor = defaultsDraft.default_executor;
  }
  if (defaultsDraft.workspace_mode && defaultsDraft.workspace_mode !== savedWs) {
    globalChanges.workspace_mode = defaultsDraft.workspace_mode;
  }
  if (defaultsDraft.codex_speed && defaultsDraft.codex_speed !== savedSpeed) {
    globalChanges.codex_speed = defaultsDraft.codex_speed;
  }
  return globalChanges;
}

function wireDefaultsDialog(): void {
  const trigger = document.getElementById('defaults-btn');
  const dialog = document.getElementById('defaults-dialog') as HTMLDialogElement | null;
  if (!trigger || !dialog) return;
  const resetPages = wireDefaultPages(dialog);
  for (const back of document.querySelectorAll<HTMLButtonElement>('dialog.pv .pv-back')) {
    back.onclick = () => back.closest('dialog')?.close();
  }
  trigger.onclick = () => {
    if (choiceBusy || !app || !state.global_defaults) return;
    defaultsDraft = {};
    modelError = '';
    dialog.dataset.conversation = state.conversation_id || '';
    dialog.showModal();
    resetPages();
    syncDefaultsDialog();
  };
  dialog.addEventListener('click', event => {
    const target = event.target as Element;
    const policyBtn = target.closest<HTMLButtonElement>('[data-dispatch-policy]');
    if (policyBtn && !policyBtn.disabled) {
      defaultsDraft.dispatch_policy = policyBtn.dataset.dispatchPolicy as DispatchPolicy;
      syncDefaultsDialog();
      return;
    }
    const transportBtn = target.closest<HTMLButtonElement>('[data-codex-transport]');
    if (transportBtn && !transportBtn.disabled) {
      defaultsDraft.codex_transport = transportBtn.dataset.codexTransport as CodexTransport;
      syncDefaultsDialog();
      return;
    }
    const autoRead = target.closest<HTMLButtonElement>('#codex-auto-read');
    if (autoRead && !autoRead.disabled) {
      defaultsDraft.codex_auto_read = autoRead.getAttribute('aria-checked') !== 'true';
      syncDefaultsDialog();
      return;
    }
    const receiptBtn = target.closest<HTMLButtonElement>('[data-default-receipt]');
    if(receiptBtn && !receiptBtn.disabled){
      defaultsDraft.dsh_receipt=receiptBtn.dataset.defaultReceipt as 'normal'|'silent';
      defaultsDraft.receipt_revision ??= state.global_defaults?.receipt_revision;
      syncDefaultsDialog();
      return;
    }
    const execBtn = target.closest<HTMLButtonElement>('[data-default-exec]');
    if (execBtn && !execBtn.disabled) {
      defaultsDraft.default_executor = execBtn.dataset.defaultExec as 'ask' | Executor;
      syncDefaultsDialog();
      return;
    }
    const wsBtn = target.closest<HTMLButtonElement>('[data-default-ws]');
    if (wsBtn && !wsBtn.disabled) {
      defaultsDraft.workspace_mode = wsBtn.dataset.defaultWs as WorkspaceMode;
      syncDefaultsDialog();
      return;
    }
    const speedBtn = target.closest<HTMLButtonElement>('[data-default-speed]');
    if (speedBtn && !speedBtn.disabled) {
      defaultsDraft.codex_speed = speedBtn.dataset.defaultSpeed as CodexSpeed;
      syncDefaultsDialog();
      return;
    }
    const modelBtn = target.closest<HTMLButtonElement>('[data-open-global-model]');
    if (modelBtn && !modelBtn.disabled && openModelSettingsFn) {
      const ex = modelBtn.dataset.openGlobalModel as Executor;
      // The model dialog stacks above the defaults form. Closing it restores
      // focus and preserves the executor, workspace and speed edits below.
      openModelSettingsFn(ex, '', false, true);
    }
  });
  const confirmBtn = document.getElementById('defaults-confirm');
  if (confirmBtn) {
    confirmBtn.onclick = async () => {
      if (choiceBusy || !dialog.open || dialog.dataset.conversation !== (state.conversation_id || '')) return;
      modelError = '';
      const globalChanges = defaultChanges();
      const draft = defaultsDraft;
      const ok = !Object.keys(globalChanges).length || await submitSetting('save_global_defaults', globalChanges);
      if (ok && draft === defaultsDraft && dialog.open) dialog.close();
      else syncDefaultsDialog();
    };
  }
}

async function requestStop(run: StopTarget, scheduled = false): Promise<void> {
  if (!scheduled) return sendStop(run);
  const current = state.sessions?.flatMap(s=>s.turns).find(t=>t.dispatch_id===run.dispatch_id &&
    (run.all_history || t.conversation_id===run.conversation_id));
  const live = stoppable(current);
  if (!live?.scheduled || live.token !== run.run_token) throw Error(tr("轮次已变化，请刷新后重试。"));
  // Keep both entry points disabled after acknowledgement until this token
  // disappears. A slow or rejected request only affects its own round.
  if (stopFeedback.get(live.key)?.pending) return;
  stopFeedback.set(live.key,{pending:true,message:tr("正在中止…")});
  render();
  try {
    await sendStop(run);
    stopFeedback.set(live.key,{pending:true,message:tr("已请求中止当前轮次")});
  } catch (error) {
    const message = error instanceof Error ? error.message : tr("中止失败，请重试");
    stopFeedback.set(live.key,{pending:false,message});
    throw error;
  } finally {
    render();
  }
}

async function sendStop(run: StopTarget): Promise<void> {
  const epoch = stateEpoch;
  let result: {requested?: boolean; error?: unknown} | undefined;
  if (isWebMode) {
    const response = await fetch('/api/dispatch/stop', {method:'POST',
      headers:{'Content-Type':'application/json', 'X-Monitor-Action':'stop'}, body:JSON.stringify(run)});
    result = await response.json();
  } else if (app && connected) {
    const reply = await app.callServerTool({name:'cancel_monitor_dispatch', arguments:run});
    result = reply.structuredContent;
  }
  if (!result?.requested) throw Error(String(result?.error || tr("终止失败，请刷新面板后重试")));
  if (epoch === stateEpoch) { lastFingerprint = ''; void pollNow(); }
}

function replyTurn(parent: string) {
  return state.sessions?.find(s => rowKey(s) === selectedKey)?.turns.find(t => t.dispatch_id === parent);
}

function editQuestion(form: HTMLFormElement, control: HTMLButtonElement | HTMLTextAreaElement): void {
  const draft = questionDrafts.get(form.dataset.question!)!;
  if (!draft.question || control.matches(':disabled')) return;
  const i = Number(control.closest<HTMLElement>('[data-item]')!.dataset.item);
  const item = draft.question.questions[i];
  const answer = draft.answers[i] ||= {selected:[], text:''};
  const multi = item.multiSelect || item.multi_select;
  // These native requests accept exactly one label or one typed answer.
  const exclusive = draft.question.kind === 'approval' || (!multi && draft.question.source === 'dsh_question');
  if (control instanceof HTMLTextAreaElement) {
    if (answer.text === control.value) return;
    answer.text = control.value;
    if (exclusive && answer.text.trim()) answer.selected = [];
  } else {
    const label = item.options![Number(control.dataset.choice)].label;
    if (answer.selected.includes(label)) answer.selected = answer.selected.filter(v => v !== label);
    else {
      answer.selected = multi ? [...answer.selected, label] : [label];
      if (exclusive) answer.text = '';
    }
  }
  draft.replyId = '';
  draft.error = '';
  syncQuestion(form);
}

async function sendQuestion(form: HTMLFormElement): Promise<void> {
  const draft = questionDrafts.get(form.dataset.question!)!;
  const {address} = draft;
  const turn = replyTurn(address.dispatch_id);
  const question = turn?.pending_questions?.find(p => p.question_id === address.question_id);
  if (!question || turn?.conversation_id !== address.conversation_id || draft.sending ||
      form.querySelector<HTMLButtonElement>('[type=submit]')!.disabled) return;
  if (!draft.question || draft.question.detail_revision || draft.question.revision !== question.revision) return;
  const answers = Object.fromEntries(draft.question.questions.map((item, i) =>
    [item.id ?? String(i + 1), {answers:answerValues(draft.answers[i])}]));
  draft.replyId ||= crypto.randomUUID();
  const args = {...address, answers, reply_id:draft.replyId, attempt_id:question.attempt_id,
    expected_question_revision:question.revision, origin:'panel'};
  draft.sending = true;
  draft.error = '';
  syncQuestion(form);
  try {
    let result: {reply_receipt?: QuestionReceipt; error?: string} | undefined;
    if (isWebMode) {
      const response = await fetch('/api/dispatch/question/reply', {method:'POST',
        headers:{'Content-Type':'application/json', 'X-Monitor-Action':'question_reply'}, body:JSON.stringify(args)});
      result = await response.json();
      if (!response.ok) throw Error(result?.error || tr("提交失败，请重试"));
    } else {
      if (!app || !connected) throw Error(tr("面板尚未连接，请稍后重试"));
      const response = await app.callServerTool({name:question.kind==='approval' && question.source==='dsh_question'?'approve_dsh_action':'reply_to_monitor_question', arguments:args});
      result = response.structuredContent;
      if (response.isError) throw Error(result?.error || tr("提交失败，请重试"));
    }
    const receipt = result?.reply_receipt;
    if (!receipt || receipt.reply_id !== args.reply_id || questionKey(receipt) !== questionKey(address) ||
        receipt.attempt_id !== question.attempt_id) throw Error(tr("未收到匹配的答题回执，请重试"));
    recordReceipt(receipt);
  } catch (error) {
    if (!draft.receipt || draft.receipt.reply_id !== args.reply_id) draft.error = error instanceof Error ? error.message : String(error);
  } finally {
    draft.sending = false;
    render();
    stateEpoch++;
    lastFingerprint = '';
    void pollNow();
  }
}

if (typeof document !== 'undefined') document.addEventListener?.('click', async event => {
  const open=(event.target as Element).closest<HTMLButtonElement>('[data-checkpoints]');
  if(!open)return;
  const owner=open.dataset.owner!, dispatch=open.dataset.checkpoints!;
  const view=document.createElement('dialog'), en=language==='en';
  view.className='goal-history';
  view.classList.add('choice','pv');
  view.setAttribute('aria-label',en?'Goal progress':'目标进度');
  view.innerHTML=`<div class="choice-head pv-head"><span class="pv-badge">${panelIcon('clock')}</span>
    <h2>${en?'Goal progress':'目标进度'}</h2>
    <button type="button" class="choice-later" aria-label="${tr('关闭')}">${panelIcon('close')}</button></div>
    <div class="pv-timeline"><div class="pv-records"></div><button class="pv-more" type="button" hidden></button></div>
    <footer role="status"></footer>`;
  const list=view.querySelector<HTMLElement>('.pv-records')!;
  const append=checkpointList(list);
  const status=view.querySelector('footer')!;
  const next=view.querySelector<HTMLButtonElement>('.pv-more')!;
  view.querySelector('button')!.onclick=()=>{view.close();view.remove()};
  view.onclose=()=>view.remove();
  document.body.append(view);view.showModal();
  let before=0;
  const load=async()=>{
    next.disabled=true;
    status.textContent=en?'Loading…':'正在读取…';
    try{
      const args={conversation_id:owner,dispatch_id:dispatch,before};
      const data=isWebMode ? await (await fetch('/api/goal?'+new URLSearchParams({...args,before:String(before)}))).json() :
        (await app!.callServerTool({name:'monitor_goal_history',arguments:args})).structuredContent as any;
      if(!view.open || (!isWebMode && owner!==state.conversation_id)){view.close();return}
      if(!Array.isArray(data?.items))throw Error();
      for(const {goal} of data.items)append(goal,goalPhaseLabel(goal.phase));
      next.textContent=tr('更早的记录');
      before=data.before;
      next.hidden=!before;
      status.textContent=list.childElementCount?(en?'Silent checkpoints. Timer polling uses separate turns.':'进度静默保存。另设的定时轮询会消耗回合。'):(en?'No checkpoints yet.':'暂无进度记录。');
    }catch{next.hidden=false;status.textContent=tr('读取失败，请重试。');next.textContent=tr('重试')}
    finally{next.disabled=false}
  };
  next.onclick=load;
  await load();
});
function chatLabel(id:string,title?:string) {
  const titles=state.chat_titles || {};
  const name=title || (Object.hasOwn(titles,id) ? titles[id] : '');
  if(!name?.trim())return id;
  const ids=new Set([...Object.keys(titles),...chatsForPanel(),senderChat()]);
  let end=8;
  while(end<id.length && [...ids].some(k=>k!==id && k.slice(0,end)===id.slice(0,end)))end++;
  return name.replace(/\s+/g,' ').trim()+' · '+id.slice(0,end);
}
type RouteTarget = {executor?:string;initiated_by?:string;owner_title?:string;session_owner?:string;owner_revision?:number;native_session_id?:string};
const ownerPicks = new Map<string,string>();
const nativeDrafts = new Map<string,{text:string;id:string}>();
let selectedInitiator = '';
function chatsForPanel() {
  return isWebMode ? Object.keys(state.chat_tokens || {}) :
    Array.from(new Set((state.sessions || []).flatMap(s=>s.turns.map(t=>t.conversation_id).filter(Boolean)))) as string[];
}
function senderChat() {
  if (hostConversation) return hostConversation;
  const chats=chatsForPanel();
  if (selectedInitiator && chats.includes(selectedInitiator)) return selectedInitiator;
  return chats.length===1 ? chats[0] : '';
}
function chatSelect() {
  if (hostConversation) return '';
  const chats=chatsForPanel();
  const sender=senderChat();
  return '<label class="recipient-choice">'+(language==='en'?'Sending from':'发起对话')+
    '<select required data-initiator><option value="">'+(language==='en'?'Select a chat':'选择发起对话')+'</option>'+
    chats.map(c=>'<option value="'+esc(c)+'" title="'+esc(c)+'"'+(sender===c?' selected':'')+'>'+esc(chatLabel(c))+'</option>').join('')+'</select></label>';
}
function ownershipKey(t:RouteTarget) {
  return JSON.stringify([senderChat(),t.executor,t.native_session_id,t.session_owner,t.owner_revision]);
}
function ownershipField(t:RouteTarget) {
  const from=senderChat(), to=t.session_owner;
  if(!from || !to || from===to)return '';
  const en=language==='en', key=ownershipKey(t);
  const options=[['',en?'Choose a chat':'请选择接收回执的对话'],
    ['switch',(en?'Switch to this chat ':'切换到当前对话 ')+chatLabel(from)],['keep',(en?'Keep sending to ':'继续发到原对话 ')+chatLabel(to,t.owner_title)]];
  return '<label class="recipient-choice">'+(en?'Where should replies and future notices go?':'本次回执和后续通知发到哪里？')+
    '<select required data-ownership data-choice="'+esc(key)+'">'+options.map(([v,label])=>
      '<option title="'+esc(v==='keep'?to:from)+'" value="'+v+'"'+(v && ownerPicks.get(key)===v?' selected':'')+'>'+esc(label)+'</option>').join('')+
    '</select></label>';
}
function ownershipArgs(t:RouteTarget,form:HTMLFormElement) {
  const sender=senderChat(), field=form.querySelector<HTMLSelectElement>('[data-ownership]');
  if(!sender || (t.session_owner && t.session_owner!==sender && (!field?.value || field.dataset.choice!==ownershipKey(t))))
    throw Error(language==='en'?'Choose a sending chat and recipient.':'请选择发起对话和收件对话。');
  return routeArgs(t,sender,field?.value);
}
function routeArgs(t:RouteTarget,sender:string,ownership?:string) {
  return {conversation_id:sender,...(ownership?{ownership}:{}),
    ...(t.owner_revision!==undefined?{expected_owner_revision:t.owner_revision}:{}),
    ...(isWebMode && state.chat_tokens?.[sender]?{chat_token:state.chat_tokens[sender]}:{})};
}
function ownerLabel(target?:RouteTarget) {
  if(target?.session_owner===undefined)return '';
  if(!target.session_owner)return language==='en'?'No linked chat':'尚未绑定对话';
  const owner=target.session_owner, from=target.initiated_by;
  return (language==='en'?'Linked chat: ':'所属对话：')+chatLabel(owner,target.owner_title)+
    (from && from!==owner ? (language==='en'?' · Sent by ':' · 发起于 ')+chatLabel(from) : '');
}
function wireOwnerFields(form:HTMLFormElement, refresh:()=>void) {
  const initiator=form.querySelector<HTMLSelectElement>('[data-initiator]');
  if(initiator)initiator.onchange=()=>{
    selectedInitiator=initiator.value;
    ownerPicks.clear();
    refresh();
  };
  const field=form.querySelector<HTMLSelectElement>('[data-ownership]');
  if(field)field.value=ownerPicks.get(field.dataset.choice!)||'';
  if(field)field.onchange=()=>{
    ownerPicks.set(field.dataset.choice!,field.value);
  };
}
function openNativeSessions() {
  const en=language==='en';
  const dialog=document.createElement('dialog');
  dialog.className='native-resume pv';
  dialog.setAttribute('aria-label',en?'Resume a native session':'续接原生会话');
  const selected=state.sessions?.find(s=>rowKey(s)===selectedKey);
  const path=hostCatalogCwd || state.catalog_cwd || selected?.project_root || selected?.cwd || '';
  const title=en?'Resume a native session':'续接原生会话';
  const subtitle=hostConversation?(en?'Sending from this chat':'使用当前对话发起'):(en?'Choose a sending chat':'选择发起对话');
  dialog.innerHTML=`<form><div class="choice-head pv-head"><span class="pv-badge">${panelIcon('native')}</span>
    <div><h2>${title}</h2><small>${subtitle}</small></div>
    <button class="choice-later" type="button" data-close aria-label="${tr('关闭')}">${panelIcon('close')}</button></div>
    <div class="native-fields">
      <div class="native-origin">${chatSelect()}
        <div class="pv-field">${tr('执行器')}<select data-engine data-segmented id="native-engine" aria-label="${tr('执行器')}">
          <option value="dsh">DSH</option><option value="codex">Codex</option></select></div>
      </div>
      <div class="native-folder">
        <label>${en?'Project directory':'项目目录'}<input required data-cwd value="${esc(path)}"></label>
        <button type="button" data-load>${panelIcon('lookup')}${en?'Find':'查找'}</button>
      </div>
      <div class="pv-session">
        <label>${en?'Session':'会话'}<select required data-sessions></select></label>
        <button type="button" data-more hidden>${en?'Load more':'加载更多'}</button>
        <div data-session-info hidden></div>
        <div data-warning hidden></div>
        <div role="status" aria-live="polite"></div>
      </div>
      <div data-recipient></div>
      <label>${en?'Message':'消息'}<textarea required maxlength="1000000" placeholder="${en?'What should this session do next?':'输入要继续处理的内容…'}"></textarea></label>
    </div>
    <footer><button type="button" data-close>${tr('取消')}</button>
    <button type="submit" disabled>${panelIcon('send')}${en?'Send':'发送'}</button></footer></form>`;
  document.body.append(dialog);
  const form=dialog.querySelector('form')!;
  const select=form.querySelector<HTMLSelectElement>('[data-sessions]')!;
  const load=form.querySelector<HTMLButtonElement>('[data-load]')!;
  const more=form.querySelector<HTMLButtonElement>('[data-more]')!;
  const engine=form.querySelector<HTMLSelectElement>('[data-engine]')!;
  const folder=form.querySelector<HTMLInputElement>('[data-cwd]')!;
  const status=form.querySelector<HTMLElement>('[role=status]')!;
  const send=form.querySelector<HTMLButtonElement>('[type=submit]')!;
  const input=form.querySelector('textarea')!;
  const recipient=form.querySelector<HTMLElement>('[data-recipient]')!;
  const info=form.querySelector<HTMLElement>('[data-session-info]')!;
  const activity=form.querySelector<HTMLElement>('[data-warning]')!;
  engine.value=selected?.executor || state.route_executor || 'dsh';
  type Native = RouteTarget & {session_id:string;title?:string;prompt?:string;warning?:string;cwd:string};
  const sessions=new Map<string,Native>();
  let next:number|null=null, epoch=0, busy=false, loading=false;
  const context=()=>JSON.stringify([senderChat(),engine.value,folder.value]);
  let requested='';
  const draftKey=()=>JSON.stringify([requested,select.value]);
  const validSelection=()=>!!senderChat() && !!select.value && sessions.has(select.value) && requested===context();
  const syncSend=()=>{
    const row=sessions.get(select.value);
    const choice=recipient.querySelector<HTMLSelectElement>('[data-ownership]');
    const cross=!!row?.session_owner && row.session_owner!==senderChat();
    send.disabled=busy || loading || !validSelection() || !input.value.trim() ||
      (cross && (!choice?.value || choice.dataset.choice!==ownershipKey(row!)));
    input.disabled=busy || !validSelection();
    load.disabled=more.disabled=loading||busy;
  };
  const clear=()=>{
    epoch++; requested=''; select.replaceChildren(); sessions.clear();
    more.hidden=true; status.textContent=''; recipient.innerHTML='';
    info.hidden=activity.hidden=true;input.value='';loading=false;syncSend();
    syncSelects(form);
  };
  const display=()=>{
    const row=sessions.get(select.value);
    if(!row){syncSend();return}
    input.value=nativeDrafts.get(draftKey())?.text || '';
    row.native_session_id=row.session_id;
    row.executor=engine.value;
    const owner=row.session_owner==='' ?
      (en?'No chat is linked yet. Sending a message will link this session to '+(isWebMode?'the selected chat.':'this chat.') :
        '尚未绑定对话。发送后将自动绑定到'+(isWebMode?'所选对话。':'当前对话。')) : ownerLabel(row);
    const warning=row.warning && engine.value==='codex' ?
      (en?'This session was active recently. If it’s open in another terminal, exit Codex there first, even if it’s waiting for input.' :
        '这个会话最近有活动。如果你在其他终端也打开了它，请先退出那里的 Codex，即使它正在等待输入。') : row.warning;
    status.textContent='';
    info.title=row.session_owner || '';
    info.innerText=[owner,row.cwd && (en?'Working folder: ':'工作目录：')+row.cwd].filter(Boolean).join('\n');
    info.hidden=false;
    activity.textContent=warning||'';
    activity.hidden=!warning;
    recipient.innerHTML=ownershipField(row);
    wireOwnerFields(form,clear);
    syncSelects(form);
    const choice=recipient.querySelector<HTMLSelectElement>('[data-ownership]');
    choice?.addEventListener('change',syncSend);
    syncSend();
  };
  wireOwnerFields(form,clear);
  syncSelects(form);
  engine.onchange=folder.oninput=clear;
  select.onchange=display;
  input.oninput=()=>{
    if(validSelection()&&!busy)nativeDrafts.set(draftKey(),{text:input.value,id:''});
    syncSend();
  };
  syncSend();
  const request=async(name:string,args:any)=>{
    if(!isWebMode){
      if(!app || !connected)throw Error(tr("面板尚未连接，请稍后重试"));
      const result=await app.callServerTool({name,arguments:args});
      const data=result.structuredContent as any;
      if(result.isError || !data)throw Error(data?.error || tr("发送失败，请重试"));
      return data;
    }
    const action=name==='open_codex_monitor'?'continue':'native';
    const response=await fetch('/api/dispatch/'+action,{method:'POST',
      headers:{'Content-Type':'application/json','X-Monitor-Action':action},
      body:JSON.stringify({...args,reply:args.prompt,executor:engine.value,conversation_id:senderChat(),chat_token:state.chat_tokens?.[senderChat()]})});
    const data=await response.json();
    if(!response.ok || data.error)throw Error(data.error || tr("发送失败，请重试"));
    return data;
  };
  const find=async(offset:number)=>{
    if(!senderChat() || !folder.value.trim()){status.textContent=en?'Choose the chat and project first.':'请先选择发起对话和项目目录。';return}
    if(!offset)clear();
    requested=context();
    const ticket=++epoch;
    loading=true;syncSend();
    status.textContent=en?'Reading local sessions…':'正在读取本地会话…';
    try {
      const data=await request('list_'+engine.value+'_sessions',{cwd:folder.value.trim(),offset,limit:30});
      if(!dialog.open || ticket!==epoch || requested!==context())return;
      for(const row of data.sessions as Native[]){
        if(typeof row.session_id!=='string'||!row.session_id.trim()||sessions.has(row.session_id))continue;
        sessions.set(row.session_id,row);
        const name = row.title || row.prompt;
        const option = new Option(name || row.session_id, row.session_id);
        if (name) option.dataset.detail = row.session_id;
        select.add(option);
      }
      next=data.next_offset; more.hidden=next==null;
      if(!sessions.size)status.textContent=en?'No sessions found in this folder. Try a different project folder.':'在这个目录下没有找到会话。请确认项目目录是否正确。';
      else display();
    }catch(e){if(ticket===epoch)status.textContent=String(e)}
    finally{if(ticket===epoch){loading=false;syncSend()}}
  };
  load.onclick=()=>void find(0);
  more.onclick=()=>void find(next||0);
  const close=()=>{
    if(!dialog.isConnected)return;
    const selected=sessions.get(select.value);
    if(selected)ownerPicks.delete(ownershipKey(selected));
    epoch++;dialog.close();dialog.remove();
  };
  for(const button of form.querySelectorAll<HTMLButtonElement>('[data-close]'))button.onclick=close;
  dialog.onclose=close;
  form.onsubmit=async e=>{
    e.preventDefault();
    const row=sessions.get(select.value);
    syncSend();
    if(!row || send.disabled)return;
    if(requested!==context()){clear();status.textContent=en?'Your selection changed. Select “Find sessions” again.':'选择已更改，请重新点击「查找会话」。';return}
    const key=draftKey(),draft=nativeDrafts.get(key) || {text:input.value,id:''};
    draft.id ||= crypto.randomUUID(); nativeDrafts.set(key,draft);
    const sender=senderChat();
    try{
      const args=ownershipArgs(row,form);
      busy=true;syncSend();form.querySelector<HTMLElement>('.native-fields')!.inert=true;
      const data=await request('open_codex_monitor',{...args,resume_session_id:row.session_id,dispatch_id:draft.id,prompt:input.value});
      if(data.dispatch_receipt?.dispatch_id!==draft.id)throw Error(tr("未收到匹配的派单回执，请重试"));
      nativeDrafts.delete(key); ownerPicks.delete(ownershipKey(row));
      close();
      if(sender!==senderChat())return;
      pinnedTarget={dispatchId:draft.id};pinResolved=false;stateEpoch++;lastFingerprint='';void pollNow();
    }catch(err){status.textContent=String(err)}
    finally{busy=false;form.querySelector<HTMLElement>('.native-fields')!.inert=false;syncSend()}
  };
  dialog.showModal();
  if(senderChat() && path)void find(0);
}

type ReplyRecipient = {id:string; title:string};
type ReceiptDraft = {key:string; request:number; policy?:string; other:boolean; target:string;
  peers?:ReplyRecipient[]; failed?:boolean};
const receiptDrafts = new Map<string,ReceiptDraft>();

// A bound App chat initiates its own replies. In a standalone panel the
// selected session's owner supplies the sender, independent of native imports.
function replySender(turn?:Turn):string {
  return hostConversation || turn?.session_owner || turn?.conversation_id || '';
}

function replyReceiptFields(): string {
  const en=language==='en';
  return `<div class="reply-options">
    <label class="receipt-choice">${en?'Receipt':'回执方式'}
      <select data-receipt><option value="normal">${en?'Normal':'正常通知'}</option><option value="silent">${en?'Silent':'静默回执'}</option></select></label>
    <label class="receipt-choice">${en?'Recipient':'接收对话'}
      <select data-recipient-mode><option value="parent">${en?'Parent chat':'继承父单'}</option><option value="other">${en?'Other chat':'其他对话'}</option></select></label>
    </div><div data-reply-target hidden>
      <label class="recipient-choice">${en?'Target chat':'目标对话'}
        <select data-reply-chat></select></label>
    </div>`;
}

async function loadReplyChats(parent:string, sender:string, owner:string, draft:ReceiptDraft) {
  const request=++draft.request;
  try {
    let peers:ReplyRecipient[];
    if(isWebMode){
      const response=await fetch('/api/dispatch/recipients',{method:'POST',
        headers:{'Content-Type':'application/json','X-Monitor-Action':'recipients'},
        body:JSON.stringify({conversation_id:sender,chat_token:state.chat_tokens?.[sender]})});
      if(!response.ok)throw Error();
      peers=(await response.json()).recipients;
    } else {
      const result=await app!.callServerTool({name:'control_dsh_watch',arguments:{conversation_id:sender,revision:0,action:'recipients'}});
      if(result.isError)throw Error();
      peers=(result.structuredContent as {recipients:ReplyRecipient[]}).recipients;
    }
    if(request!==draft.request || !Array.isArray(peers))throw Error();
    draft.peers=peers.filter(peer=>peer.id!==owner && peer.id!==sender);
    if(sender!==owner)draft.peers.unshift({id:sender,title:chatLabel(sender)});
  } catch { if(request===draft.request)draft.failed=true; }
  if(receiptDrafts.get(parent)!==draft || request!==draft.request || replySender(replyTurn(parent))!==sender)return;
  const form=document.querySelector<HTMLFormElement>('form[data-parent="'+CSS.escape(parent)+'"]');
  if(form)syncReply(form);
}

function syncReceipt(form:HTMLFormElement, turn:Turn, busy:boolean):boolean {
  const parent=form.dataset.parent!;
  const choice=form.querySelector<HTMLSelectElement>('[data-receipt]');
  if(!choice)return true;
  const mode=form.querySelector<HTMLSelectElement>('[data-recipient-mode]')!;
  const chat=form.querySelector<HTMLSelectElement>('[data-reply-chat]')!;
  const sender=replySender(turn);
  const key=JSON.stringify([sender,turn.session_owner,turn.conversation_id,turn.latest_parent,turn.native_session_id,turn.owner_revision,turn.continue_revision]);
  let pref=receiptDrafts.get(parent);
  if(pref?.key!==key){
    pref={key,request:0,other:false,target:'',policy:pref?.policy};
    receiptDrafts.set(parent,pref);
  }
  const saved=pref;
  choice.value=saved.policy || turn.continue_receipt_policy || turn.receipt_policy || 'normal';
  mode.value=saved.other?'other':'parent';
  choice.disabled=busy;
  mode.disabled=busy || !sender;
  choice.onchange=()=>{saved.policy=choice.value;syncReply(form)};
  mode.onchange=()=>{
    saved.other=mode.value==='other';
    saved.target='';
    if(saved.other){
      saved.peers=undefined;
      saved.failed=false;
      void loadReplyChats(parent,sender,turn.session_owner || turn.conversation_id!,saved);
    }
    syncReply(form);
  };
  form.querySelector<HTMLElement>('[data-reply-target]')!.hidden=!saved.other;
  chat.disabled=busy || !saved.other || !saved.peers?.length;
  chat.required=saved.other;
  if(saved.other){
    const en=language==='en';
    const hint=saved.failed ? (en?'Could not load chats. Reselect Other chat.':'读取失败，请重新选择其他对话') :
      !saved.peers ? (en?'Loading…':'正在读取…') : !saved.peers.length ?
        (en?'No other chats in this project':'同项目下暂无其他对话') : (en?'Choose a chat':'选择对话');
    const peers=saved.peers || [];
    if(chat.options[0]?.text!==hint || chat.options.length!==peers.length+1 || peers.some((p,i)=>chat.options[i+1]?.value!==p.id)){
      chat.replaceChildren(new Option(hint,''));
      for(const peer of peers){
        const option=new Option(peer.title || peer.id,peer.id);
        if(peer.title)option.dataset.detail=peer.id;
        chat.add(option);
      }
    }
    chat.value=saved.target;
    chat.onchange=()=>{saved.target=chat.value;syncReply(form)};
  }
  return !saved.other || !!chat.value;
}

function replyRecipientHint(turn:Turn, draft?:ReceiptDraft):string {
  const en=language==='en';
  const other=draft?.other;
  if(other && !draft.target){
    if(draft.failed)return en?'Reselect Other chat to try again.':'请重新选择「其他对话」重试。';
    if(!draft.peers)return en?'Loading chats…':'正在读取对话…';
    if(!draft.peers.length)return en?'No other chats available.':'暂无可选的其他对话。';
    return en?'Choose a target chat.':'请选择目标对话。';
  }
  // Keep follows the latest session owner even when replying from an older turn.
  const id=other ? draft.target : turn.session_owner || turn.conversation_id || '';
  const titles=state.chat_titles || {};
  const peer=other ? draft.peers?.find(p=>p.id===id) : undefined;
  const title=(Object.hasOwn(titles,id) ? titles[id] : '') || peer?.title || '';
  const duplicate=title && Object.keys(titles).some(key=>key!==id && titles[key]===title);
  const name=(duplicate ? chatLabel(id,title) : title.trim()) || id || (en?'the parent chat':'父单所属对话');
  const silent=(draft?.policy || turn.continue_receipt_policy || turn.receipt_policy)==='silent';
  const destination=other
    ? en?'The session, receipt and future notices will go to “'+name+'”.':'会话、回执和后续通知将转交给「'+name+'」。'
    : en?'The receipt will go to “'+name+'”.':'回执将发至「'+name+'」。';
  return destination+(silent ? (en?' No alert on ordinary success.':'正常完成时不提醒。') : '');
}

const steerNotices = new Map<string, PanelSteer>();

function steerStatus(receipt: PanelSteer): string {
  if (receipt.child_dispatch_id || receipt.delivery_state === 'continued') return tr("补充指令已转为续跑。");
  if (receipt.delivery_state === 'delivered') return tr("补充指令已送达。");
  if (receipt.delivery_state === 'failed') return tr("未确认送达，请先核对执行记录。");
  return tr("已提交，等待执行器接收。");
}

function canSteer(turn?: Turn): boolean {
  return !!turn?.dispatch_id && !!turn.conversation_id
    && (turn.worker_running === true || turn.status === 'running')
    && !turn.pending_questions?.length;
}

function syncReply(form: HTMLFormElement): void {
  const parent = form.dataset.parent!;
  const turn = replyTurn(parent);
  const draft = replyDrafts.get(parent);
  const input = form.querySelector('textarea')!;
  const text = draft?.text || '';
  const validReceipt=!!turn && syncReceipt(form,turn,!!draft?.sending);
  const drawer = form.closest<HTMLDetailsElement>('.reply-drawer');
  if (drawer) {
    drawer.querySelector('summary small')!.textContent = text ? tr("草稿") : '';
    if (draft?.error) drawer.open = true;
  }
  if (input.value !== text) input.value = text;
  input.readOnly = !!draft?.sending;
  input.setCustomValidity(text.trim() ? '' : tr("请先填写回复。"));
  const steering = !canContinue(turn) && canSteer(turn);
  const exec = steering && turn?.transport_kind === 'codex_exec';
  const sent = steering && !text ? steerNotices.get(parent) : undefined;
  const latest = turn?.panel_steer;
  const receipt = sent && latest?.steer_id === sent.steer_id ? latest : sent;
  const sentSteer = receipt && receipt.delivery_state !== 'failed' && receipt.delivery_state !== 'continued';
  form.dataset.mode = steering ? 'steer' : canContinue(turn) ? 'continue' : 'idle';
  form.dataset.steerSent = sentSteer ? '1' : '0';
  input.placeholder = steering ? tr("输入补充指令…") : tr("写下给执行器的回复…");
  const button = form.querySelector<HTMLButtonElement>('button[type=submit]')!;
  syncSelects(form);
  const busyGoal = goalResumeBusy(turn, text);
  button.disabled = !validReceipt || (!canContinue(turn) && !steering) || busyGoal || input.readOnly || !replySender(turn);
  button.textContent = input.readOnly ? tr("发送中…") : exec ? tr("提交补充") : steering ? tr("插队发送") : tr("回复并继续");
  const hint = form.querySelector('.reply-actions small')!;
  const recipient=turn && canContinue(turn) ? replyRecipientHint(turn,receiptDrafts.get(parent)) : '';
  if (turn?.dsh_external_running) {
    hint.textContent = busyGoal ? tr("请等当前回合结束后再恢复目标。")
      : canContinue(turn) ? tr("定时任务执行中。发送后最多等 120 秒，空闲后继续。")+' '+recipient
      : tr("DSH 会话正在使用中，请等当前回合结束。");
  } else hint.textContent = canContinue(turn)
    ? (turn?.latest_parent ? (language==='en'?'Continues after the latest turn. ':'将从最新一轮继续。') : '')+recipient
    : steering
      ? sentSteer ? steerStatus(receipt)
        : exec ? tr("exec 不支持中途插话。本轮结束后会尝试续跑。")
        : tr("若本轮已结束，会尝试续跑。")
      : turn?.worker_running || turn?.status === 'running'
        ? tr("本轮正在执行，可先写草稿。需要你确认时会提醒你，本轮结束后也可以继续。")
        : tr("请从最新可续跑轮次发送");
  const error = form.querySelector('p')!;
  error.textContent = draft?.error || '';
  error.hidden = !error.textContent;
}

async function sendReply(form: HTMLFormElement): Promise<void> {
  const parent = form.dataset.parent!;
  const draft = replyDrafts.get(parent);
  const turn = replyTurn(parent);
  const continuing = canContinue(turn);
  const steering = !continuing && canSteer(turn);
  if ((!continuing && !steering) || !turn?.conversation_id || !draft?.text.trim() || draft.sending) return;
  if (goalResumeBusy(turn, draft.text)) return;
  draft.dispatchId ||= crypto.randomUUID();
  draft.sending = true;
  draft.error = '';
  steerNotices.delete(parent);
  syncReply(form);
  try {
    if (steering) {
      const steerArgs = {
        dispatch_id: parent, steer_id: draft.dispatchId, conversation_id: turn.conversation_id,
        message: draft.text, delivery_mode: 'steer', fallback: 'continue', origin: 'panel',
      };
      type SteerResult = { steer_receipt?: PanelSteer; error?: string };
      let result: SteerResult | undefined;
      if (isWebMode) {
        const response = await fetch('/api/dispatch/steer', {method:'POST',
          headers:{'Content-Type':'application/json', 'X-Monitor-Action':'steer'}, body:JSON.stringify(steerArgs)});
        result = await response.json();
        if (!response.ok) throw Error(result?.error || tr("发送失败，请重试"));
      } else {
        if (!app || !connected) throw Error(tr("面板尚未连接，请稍后重试"));
        const response = await app.callServerTool({name:'steer_monitor_dispatch', arguments:steerArgs});
        result = response.structuredContent as SteerResult;
        if (response.isError) throw Error(result?.error || tr("发送失败，请重试"));
      }
      const receipt = result?.steer_receipt;
      if (!receipt || receipt.steer_id !== steerArgs.steer_id) throw Error(result?.error || tr("未收到匹配的插队回执，请重试"));
      if (receipt.delivery_state === 'failed') throw Error(steerStatus(receipt));
      replyDrafts.delete(parent);
      if (receipt.child_dispatch_id) {
        pinnedTarget = {dispatchId: receipt.child_dispatch_id};
        pinResolved = false;
        runningAtPinRelease = null;
      } else {
        steerNotices.set(parent, receipt);
      }
      stateEpoch++;
      lastFingerprint = '';
      render();
      void pollNow();
      return;
    }
    const choice=form.querySelector<HTMLSelectElement>('[data-receipt]');
    const pref=choice && receiptDrafts.get(parent);
    const recipient=pref?.other ? pref.target : '';
    if(pref?.other && !recipient)throw Error(language==='en'?'Choose a chat.':'请选择接收对话。');
    const scope=routeArgs(turn,replySender(turn),recipient?'switch':'keep');
    const policy=recipient ? choice!.value : pref?.policy;
    const args = {parent_dispatch_id:turn.latest_parent||parent, dispatch_id:draft.dispatchId, ...scope,
      expected_parent_revision:turn.continue_revision || '', reply:draft.text, origin:'panel'};
    type ReplyResult = DashboardState & {dispatch_receipt?: {dispatch_id:string;recipient?:string;ownership?:string}; error?:string};
    let result: ReplyResult | undefined;
    if (isWebMode) {
      const response = await fetch('/api/dispatch/continue', {method:'POST',
        headers:{'Content-Type':'application/json', 'X-Monitor-Action':'continue'}, body:JSON.stringify({...args,
          ...(policy?{receipt_policy:policy}:{}),...(recipient?{recipient}:{})})});
      result = await response.json();
      if (!response.ok) throw Error(result?.error || tr("发送失败，请重试"));
    } else {
      if (!app || !connected) throw Error(tr("面板尚未连接，请稍后重试"));
      if(policy){
        const {conversation_id,origin,...fields}=args;
        const grant=await app.callServerTool({name:'control_dsh_watch',arguments:{
          conversation_id,revision:0,action:'override',data:{...fields,receipt_policy:policy,...(recipient?{recipient}:{})}
        }},{timeout:260000});
        if(grant.isError || !(grant.structuredContent as any)?.confirmed || (hostConversation && conversation_id!==hostConversation) || receiptDrafts.get(parent)!==pref) {
          throw Error(language==='en'?'Receipt confirmation cancelled.':'本次回执设置未确认。');
        }
      }
      const response = await app.callServerTool({name:'continue_monitor_dispatch', arguments:policy?{...args,receipt_policy:policy}:args});
      result = response.structuredContent as ReplyResult;
      if (response.isError) throw Error(result?.error || tr("发送失败，请重试"));
    }
    if (result?.dispatch_receipt?.dispatch_id !== args.dispatch_id) throw Error(result?.error || tr("未收到匹配的派单回执，请重试"));
    replyDrafts.delete(parent);
    receiptDrafts.delete(parent);
    if (hostConversation && hostConversation !== args.conversation_id) return;
    turn.can_continue = false;
    pinnedTarget = {dispatchId:args.dispatch_id};
    pinResolved = false;
    runningAtPinRelease = null;
    stateEpoch++;
    lastFingerprint = '';
    const receipt = result.dispatch_receipt;
    if (recipient && receipt.recipient===recipient && recipient!==hostConversation) {
      homeSelection={key:selectedKey,sid:selectedSid};
      browseOwner=recipient;
      allHistory=true;
      historyPage=deckPage=0;
      listRevision='';
      deckExpanded=false;
      syncHistoryScopes();
    }
    if (browseOwner && receipt.ownership === 'switch' && receipt.recipient === hostConversation) {
      browseOwner = '';
      deckPage = 0;
      listRevision = '';
      homeSelection = null;
      deckExpanded = false;
      allHistory = false;
      historyPage = 0;
      syncHistoryScopes();
    }
    // A keep receipt's host-scoped snapshot omits the foreign deck. Keep the
    // selected row until the all-history read returns the real child.
    if (!browseOwner && isDashboardState(result)) applyIncoming({...result, focus_dispatch_id:args.dispatch_id});
    else render();
    void pollNow();
  } catch (error) {
    draft.error = error instanceof Error ? error.message : String(error);
    lastFingerprint = '';
    void pollNow();
  } finally {
    draft.sending = false;
    const current = document.querySelector<HTMLFormElement>(`form[data-parent="${CSS.escape(parent)}"]`);
    if (current) syncReply(current);
  }
}

function wireFollowupHint() {
  const bar = document.getElementById('dispatch-followup');
  const button = document.getElementById('followup-help');
  const tip = document.getElementById('followup-tip');
  if (!bar || !button || !tip) return;
  const summary = document.getElementById('followup-summary')!;
  const current = document.getElementById('followup-current')!;
  const detail = document.getElementById('followup-detail')!;
  const preview = document.getElementById('followup-preview')!;
  const actions = document.getElementById('followup-actions')!;
  const next = document.getElementById('route-receipt') as HTMLButtonElement;
  const shortcut = document.getElementById('inspection-shortcut')!;
  const inspection = document.getElementById('inspection-entry')!;
  let pinned = false;
  let returningFromSettings = false;
  const dialog = document.getElementById('inspection-dialog') as HTMLDialogElement;
  // Focus is restored before close fires. An earlier close can arrive after a quick reopen.
  dialog.addEventListener('close', () => { if (!dialog.open) returningFromSettings = false; });
  let context = '';
  const position = () => {
    if (tip.hidden) return;
    const anchor = button.getBoundingClientRect();
    const left = Math.min(anchor.left, window.innerWidth - tip.offsetWidth - 8);
    const below = anchor.bottom + 6;
    const spaceBelow = window.innerHeight - below - 8;
    const spaceAbove = anchor.top - 14;
    const above = spaceBelow < tip.scrollHeight + 2 && spaceAbove > spaceBelow;
    tip.style.maxHeight = Math.max(0, above ? spaceAbove : spaceBelow) + 'px';
    const top = above ? anchor.top - tip.offsetHeight - 6 : below;
    tip.style.left = Math.max(8, left) + 'px';
    tip.style.top = Math.max(8, top) + 'px';
  };
  const layout = () => {
    preview.hidden = pinned || next.hidden;
    shortcut.hidden = inspection.hidden;
    actions.hidden = !pinned || (next.hidden && shortcut.hidden);
    tip.setAttribute('role', actions.hidden ? 'tooltip' : 'group');
    position();
  };
  const show = (visible: boolean) => {
    if (visible && !bar.hidden) {
      tip.hidden = false;
      tip.showPopover();
      layout();
    } else {
      pinned = false;
      tip.hidePopover();
      tip.hidden = true;
    }
    button.setAttribute('aria-expanded', String(!tip.hidden));
  };
  window.addEventListener('resize', position);
  button.addEventListener('pointerenter', e => { if (e.pointerType !== 'touch') show(true); });
  button.addEventListener('focus', () => { if (!returningFromSettings) show(true); });
  button.addEventListener('click', () => { pinned = !pinned; show(pinned); });
  bar.addEventListener('focusout', e => {
    if (!bar.contains(e.relatedTarget as Node | null)) show(false);
  });
  bar.addEventListener('pointerleave', () => {
    if (!pinned && !button.matches(':focus-visible')) show(false);
  });
  document.addEventListener('pointerdown', e => {
    if (!tip.hidden && !bar.contains(e.target as Node)) show(false);
  });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape' || tip.hidden) return;
    if (tip.contains(document.activeElement)) button.focus({preventScroll:true});
    show(false);
  });
  for (const action of [next, shortcut]) {
    action.onclick = () => {
      show(false);
      openInspection(0, '', button, action === next);
      returningFromSettings = dialog.open;
    };
  }
  return (mode: FollowupMode | undefined, owner: string, receipt?: string) => {
    const label = followupLabel(mode);
    // A pinned menu must not carry a next-task action into another chat or route.
    const key = JSON.stringify([owner, mode, language, !!receipt, inspection.hidden]);
    if (context !== key && !tip.hidden) show(false);
    context = key;
    bar.hidden = !label && !receipt;
    bar.dataset.mode = mode || '';
    button.toggleAttribute('data-clock', mode === 'timer' && !receipt);
    button.dataset.silent = String(receipt === 'silent');
    summary.hidden = !label;
    current.textContent = label;
    detail.textContent = !label ? '' : mode === 'event'
      ? tr("有结果或问题时通知原对话。") : tr("原对话会定时检查进展。");
    next.hidden = !receipt;
    next.disabled = choiceBusy;
    const name = language === 'en' ? 'Next DSH task' : '下一单 DSH 回执';
    const policy = language === 'en'
      ? (receipt === 'silent' ? 'Silent' : 'Normal')
      : (receipt === 'silent' ? '静默完成' : '正常通知');
    next.querySelector('span')!.textContent = name;
    next.querySelector('small')!.textContent = policy;
    preview.textContent = receipt ? name + (language === 'en' ? ': ' : '：') + policy : '';
    button.setAttribute('aria-labelledby', receipt ? 'followup-current followup-preview' : 'followup-current');
    if (!tip.hidden) layout();
  };
}

function wireControls(): void {
  syncFollowup = wireFollowupHint();
  wireDeckSize(()=>{deckExpanded=true;render()});
  const sessionActions = wireTaskTools({
    current:()=>state, find:replyTurn, escape:esc,
    save:async args=>{
      const ok = await submitSetting('save_global_defaults', args);
      return ok ? {} : {error:modelError || tr("保存失败，请重试")};
    },
    async call(name,args){
      if(!app)throw Error(tr("请在 Monitor 面板中打开"));
      const owner=state.conversation_id;
      const response=await app.callServerTool({name,arguments:args},{timeout:180000});
      if(owner!==state.conversation_id)throw Error(tr("对话已切换"));
      const raw = response.structuredContent;
      const data = raw && typeof raw === 'object' && !Array.isArray(raw) ? raw as Record<string, unknown> : undefined;
      if(response.isError||!data||data.error)throw Error(String(data?.error||(response.content as any[])?.find(c=>c.type==="text")?.text||tr("操作失败")));
      if(isDashboardState(data))applyIncoming(data);
      return data;
    }
  });
  const feed = document.getElementById('chat-feed');
  document.addEventListener?.('selectionchange', () => {
    const selection = window.getSelection?.();
    if (feedUpdateDeferred && (!selection || selection.isCollapsed || !feed?.contains(selection.anchorNode))) render();
  });
  function fillDisclosure(detail: HTMLDetailsElement) {
    if (detail.matches('.step-box')) openDetail(detail);
    if (detail.matches('.trace-drawer')) detail.querySelectorAll<HTMLDetailsElement>('.step-box[open]').forEach(openDetail);
  }
  feed?.addEventListener('click', event => {
    const detail = (event.target as Element).closest('summary')?.parentElement as HTMLDetailsElement | null;
    if (detail && !detail.open) {
      fillDisclosure(detail);
      if (detail.classList.contains('reply-drawer')) requestAnimationFrame(() => {
        if (detail.open && detail.isConnected) {
          if(deckExpanded && (innerHeight<720 || innerWidth<450)){deckExpanded=false;render()}
          detail.querySelector('textarea')?.focus({preventScroll:true});
          detail.scrollIntoView({block:'nearest'});
        }
      });
    }
  });
  feed?.addEventListener('toggle', event => {
    const detail = event.target as HTMLDetailsElement;
    if (detail.open && !detail.parentElement?.closest('details:not([open])')) fillDisclosure(detail);
  }, true);
  feed?.addEventListener('scroll', event => {
    const el = event.target as HTMLElement;
    if (!lastRenderedSid || !el.matches?.('.step-out, .diff-view, .prompt-full') || el.closest('details:not([open])')) return;
    const key = el.closest<HTMLElement>('details[data-key]')?.dataset.key;
    if (!key) return;
    const saved = taskLogDetails.get(lastRenderedSid) || {open:[], inner:new Map<string, number>()};
    saved.inner.set(scrollKey(el, key), el.scrollTop);
    taskLogDetails.set(lastRenderedSid, saved);
  }, true);
  feed?.addEventListener('focusout', event => {
    rememberEditor(event.target as HTMLTextAreaElement);
  });
  document.getElementById('question-notices')?.addEventListener('click', event => {
    const button = (event.target as Element).closest<HTMLButtonElement>('[data-target-question]');
    const notice = state.pending_questions?.find(n => questionKey(n) === button?.dataset.targetQuestion);
    if (!notice) return;
    const row = state.sessions?.find(s => matchesDispatch(s, notice.dispatch_id));
    selectSession(row ? rowKey(row) : null);
    targetQuestion = questionKey(notice);
    revealQuestion();
    if (targetQuestion) {
      if (notice.deck_page != null) {
        listRevision = '';
        deckPage = notice.deck_page;
        if (sharedPages()) historyPage = deckPage;
      }
      // The bounded history snapshot can contain the notice but omit its turn.
      pinnedTarget = {sessionId:notice.session_id, dispatchId:notice.dispatch_id};
      pinResolved = false;
      if (!hostConversation) viewedConversation = notice.conversation_id;
      stateEpoch++;
      lastFingerprint = '';
      void pollNow();
    }
  });
  feed?.addEventListener('click', event => {
    const option = (event.target as Element).closest<HTMLButtonElement>('[data-choice]');
    if (option?.form) editQuestion(option.form, option);
  });
  feed?.addEventListener('input', event => {
    const input = event.target as HTMLTextAreaElement;
    if (input.form?.dataset.question) {
      editQuestion(input.form, input);
      return;
    }
    const form = input.closest<HTMLFormElement>('form[data-parent]');
    if (!form || !input.matches('textarea')) return;
    const parent = form.dataset.parent!;
    steerNotices.delete(parent);
    if (input.value !== replyDrafts.get(parent)?.text) {
      if (input.value) replyDrafts.set(parent, {text:input.value, dispatchId:'', error:'', sending:false});
      else replyDrafts.delete(parent);
    }
    syncReply(form);
  });
  feed?.addEventListener('keydown', event => {
    const input = event.target as HTMLTextAreaElement;
    if (input.matches('textarea') && event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
      event.preventDefault();
      const submit = input.form?.querySelector<HTMLButtonElement>('[type=submit]');
      if (submit && !submit.disabled) input.form?.requestSubmit(submit);
    }
  });
  feed?.addEventListener('submit', event => {
    event.preventDefault();
    const form = event.target as HTMLFormElement;
    if (form.dataset.question) void sendQuestion(form);
    else void sendReply(form);
  });
  document.getElementById('mt-expand-btn')?.addEventListener('click', () => {
    deckExpanded = !deckExpanded;
    render();
  });
  const deckList = document.getElementById('multi-deck-list');
  if (deckList) deckList.onclick = event => {
    const card = (event.target as Element).closest<HTMLButtonElement>('.mt-card');
    if (card?.dataset.sid) selectSession(card.dataset.row || card.dataset.sid);
  };
  wireModelSettings();
  wireWorkspaceDialog();
  wireDefaultsDialog();
  wireOverflowMenu();
  refreshConversationMenu = wireConversationMenu(sid => {
    if (demoMode) return;
    const session = state.sessions?.find(s => rowKey(s) === sid);
    const did = session?.dispatch_ids?.[0];
    if (!session || !did) return;
    const scope = {conversation_id:panelConversation() || state.conversation_id || '', all_history:allHistory};
    const turn = session.turns.at(-1);
    const action = stoppable(turn);
    const stop = action ? {...scope, dispatch_id:action.id, run_token:action.token} : undefined;
    // A history row may be unselected or truncated. Use its own native ID
    // and an owning dispatch, never the active chat or a provisional row ID.
    const source = [...session.turns].reverse().find(t => t.native_session_id && t.dispatch_id &&
      t.conversation_id && (scope.all_history || t.conversation_id === scope.conversation_id));
    const native = source && {
      native_session_id:source.native_session_id!,
      dispatch_id:source.dispatch_id!,
      conversation_id:source.conversation_id!,
    };
    const watchTarget=isWebMode ? webScheduleTarget(session)?.key : app && !scope.all_history && turn?.conversation_id===scope.conversation_id &&
      (!hostConversation || hostConversation===scope.conversation_id) ? turn?.dispatch_id : undefined;
    const workspace = turn?.workspace;
    const project = state.history_projects?.[displayOwner(session)];
    const info = [
      [tr("反重力项目"), project ? [project.name,project.id].filter(Boolean).join(' · ') : tr("项目未知")],
      [tr("管理对话"), displayOwner(session) ? [state.chat_titles?.[displayOwner(session)],displayOwner(session)].filter(Boolean).join(' · ') : tr("对话未知")],
      [tr("执行器"), executorLabel(session.executor)],
      [tr("派单 ID"), session.dispatch_ids?.join(', ') || did],
      [tr("原生会话 ID"), source?.native_session_id],
      [tr("DSH 工作区"), session.dsh_workspace ? [session.dsh_workspace.title,session.dsh_workspace.id].filter(Boolean).join(' · ') : ''],
      ['CWD',workspace?.directory || session.cwd],
      [tr("源目录"),workspace?.source],
      ['Worktree',workspace?.actual === 'worktree' ? workspace.directory : ''],
      [tr("并行写入"),workspace?.active?.filter(p=>p.shared).map(p=>[p.executor,p.dispatch_id,p.conversation_id,p.directory].filter(Boolean).join(' · ')).join('\n') ||
        workspace?.shared_with?.join(', ')],
    ].filter(([,value])=>!!value).map(([label,value])=>label+'\n'+value).join('\n\n');
    return {...scope, row:sid, session_id:session.session_id, dispatch_id:did, title:taskTitle(session), stop,
      scheduled:action?.scheduled, stopPending:action?.scheduled && stopFeedback.get(action.key)?.pending, native,watchTarget,info};
  }, async ({session_id, dispatch_id, conversation_id, all_history}, confirmation) => {
    const args = {session_id, dispatch_id, conversation_id, all_history, confirmation};
    let result: DeleteReply | undefined;
    if (isWebMode) {
      const response = await fetch('/api/conversation/delete', {method:'POST',
        headers:{'Content-Type':'application/json', 'X-Monitor-Action':'delete'}, body:JSON.stringify(args)});
      result = await response.json();
    } else if (app && connected) {
      const reply = await app.callServerTool({name:'delete_monitor_chat', arguments:args});
      result = reply.structuredContent as DeleteReply | undefined;
    }
    if (!result || result.error) throw Error(result?.error || tr("请重新加载 Monitor MCP 后重试"));
    return result;
  }, (target, ids) => {
    stateEpoch++;
    state.sessions = state.sessions?.filter(s => rowKey(s) !== target.row && !ids.some(id => matchesDispatch(s, id)));
    if (pinnedTarget?.sessionId === target.session_id || ids.includes(pinnedTarget?.dispatchId || '')) pinnedTarget = null;
    lastFingerprint = '';
    render();
    void pollNow();
  }, requestStop, sessionActions?.copySession, app ? sessionActions?.exportSession : undefined,
    (id,button)=>openInspection(1,id,button));
  const codexIcon = document.getElementById('route-codex-icon');
  if (codexIcon) codexIcon.innerHTML = MINI_OPENAI_SVG;
  document.addEventListener?.('click', event => {
    const stop = (event.target as Element).closest<HTMLButtonElement>('[data-stop-job]');
    if (stop) {
      const token = stop.dataset.run!;
      if (stop.hasAttribute('data-schedule-stop')) {
        const current = stoppable(replyTurn(stop.dataset.stopJob!));
        if (!current?.scheduled || current.token !== token || stopFeedback.get(current.key)?.pending) return;
        void requestStop({dispatch_id:current.id,run_token:token,
          conversation_id:panelConversation() || state.conversation_id || '',all_history:allHistory}, true)
          .catch(() => { /* The round's status is rendered by requestStop. */ });
        return;
      }
      if (stopFeedback.get(token)?.pending) return;
      stopFeedback.set(token, {pending:true, message:tr("正在中止…")});
      stop.textContent = tr("正在中止…");
      stop.disabled = true;
      void requestStop({dispatch_id:stop.dataset.stopJob!, run_token:stop.dataset.run!,
        conversation_id:panelConversation() || state.conversation_id || '', all_history:allHistory,
      }).catch(error => {
        stopFeedback.set(token, {pending:false, message:String(error.message || tr("中止失败，请重试"))});
        render();
      });
      return;
    }
    const native = (event.target as Element).closest<HTMLButtonElement>('button[data-native-seq]');
    if (native) { void readNativePage(native); return; }
    const text = (event.target as Element).closest<HTMLButtonElement>('button[data-text-field]');
    if (text) { void loadTurnText(text); return; }
    const older = (event.target as Element).closest<HTMLButtonElement>('.older-events[data-before]');
    if (older) { void loadEarlier(older); return; }
    const trace = (event.target as Element).closest('summary.trace-summary')?.parentElement as HTMLDetailsElement | null;
    if (trace?.dataset.key) userToggledTraces.set(trace.dataset.key, !trace.open);
    const page = (event.target as Element).closest<HTMLButtonElement>('.history-more');
    if (page) {
      changePage(page);
      return;
    }
    const header = (event.target as Element).closest<HTMLElement>('.task-group,.proj-head,.history-chat-title');
    const group = header?.parentElement as HTMLDetailsElement | null;
    if (!group?.dataset.key) return;
    event.preventDefault();
    const open = !group.open;
    userToggledGroups.set(group.dataset.key, open);
    document.querySelectorAll<HTMLDetailsElement>('.task-section,.proj-group,.history-chat').forEach(el => {
      if (el.dataset.key === group.dataset.key) el.open = open;
    });
  });
  document.querySelectorAll<HTMLButtonElement>('[data-route-pick], [data-pick]').forEach((btn) => {
    btn.onclick = () => {
      const executor = (btn.dataset.pick || btn.dataset.routePick) as Executor;
      if (btn.dataset.pick && state.pending_choice) {
        void confirmDispatch(executor);
      } else if (btn.dataset.routePick) {
        void submitSetting('set_monitor_executor', { executor });
      }
    };
  });
  function saveSpeed(speed: CodexSpeed): void {
    void submitSetting('set_codex_dispatch_speed', { speed,
      ...(state.pending_choice ? { dispatch_id: state.pending_choice.dispatch_id } : {}) });
  }
  const choiceFast = document.getElementById('choice-fast') as HTMLButtonElement | null;
  if (choiceFast) choiceFast.onclick = () => {
    const pending = state.pending_choice;
    if (!pending) return;
    choiceSpeedDraft = {dispatchId: pending.dispatch_id, fast: !choiceFastEnabled(pending)};
    render();
  };
  document.querySelectorAll<HTMLButtonElement>('[data-fast]').forEach((btn) => {
    btn.onclick = () => saveSpeed(btn.getAttribute('aria-checked') === 'true' ? 'standard' : 'fast');
  });
  document.querySelectorAll<HTMLButtonElement>('[data-reset-speed]').forEach((btn) => {
    btn.onclick = () => saveSpeed('inherit');
  });
  document.querySelectorAll<HTMLButtonElement>('[data-retry]').forEach((btn) => {
    btn.onclick = () => { refreshExecutors = true; lastFingerprint = ''; choiceError = ''; void pollNow(); };
  });
  const dialog = document.getElementById('first-choice') as HTMLDialogElement | null;
  if (dialog) {
    const later = () => {
      if (choiceBusy || !state.pending_choice) return;
      deferredDispatch = state.pending_choice.dispatch_id;
      render();
    };
    dialog.oncancel = (event) => { event.preventDefault(); later(); };
    document.getElementById('cancel-pending')!.onclick = () => {
      if (state.pending_choice) void submitSetting('cancel_pending_dispatch', {dispatch_id: state.pending_choice.dispatch_id});
    };
    document.getElementById('reopen-choice')!.onclick = () => { deferredDispatch = ''; render(); };
  }
  for (const [id, icon] of [['choice-source', GEMINI_SVG], ['choice-codex', OPENAI_SVG], ['choice-dsh', DSH_SVG]]) {
    const node = document.getElementById(id);
    if (node) node.innerHTML = icon;
  }
  const followBtn = document.getElementById('follow-btn');
  if (followBtn) {
    syncFollowUi();
    followBtn.onclick = () => {
      pinnedTarget = null;
      runningAtPinRelease = null;
      autoFollow = !autoFollow;
      inspectedSession = null;
      if (state.conversation_id) {
        try { localStorage.setItem('ag_monitor_follow:' + state.conversation_id, autoFollow ? 'on' : 'off'); } catch { /* optional */ }
      }
      syncFollowUi();
      render();
    };
  }
  const picker = document.getElementById('task-picker') as HTMLDetailsElement | null;
  if (picker) {
    const trigger = document.getElementById('task-trigger')!;
    const menu = document.getElementById('task-options')!;
    const buttons = [...document.querySelectorAll<HTMLButtonElement>('#mt-heading,#single-heading')];
    for (const button of buttons) {
      button.onclick = () => {
        picker.open = !picker.open;
        if (picker.open) document.getElementById('picker-search')?.focus({preventScroll:true});
      };
    }
    picker.addEventListener('toggle', () => buttons.forEach(b => b.setAttribute('aria-expanded', String(picker.open))));
    const close = () => {
      picker.open = false;
      const opener = buttons.find(b => b.getClientRects().length) || trigger;
      opener.focus({preventScroll:true});
    };
    menu.onclick = event => {
      const item = (event.target as Element).closest<HTMLButtonElement>('button[data-sid]');
      if (item?.dataset.sid) { close(); selectSession(item.dataset.row || item.dataset.sid); }
    };
    picker.onkeydown = event => {
      if (event.key === 'Escape' && picker.open) { event.preventDefault(); close(); return; }
      if ((event.target as HTMLElement).matches('input,select') || !['ArrowDown','ArrowUp','Home','End'].includes(event.key)) return;
      const items = [...menu.querySelectorAll<HTMLElement>('.task-group,.history-chat-title,.task-option,.history-more')]
        .filter(item => item.getClientRects().length);
      if (!items.length) return;
      event.preventDefault();
      const wasOpen = picker.open;
      picker.open = true;
      const idx = items.indexOf(document.activeElement as HTMLButtonElement);
      const active = items.findIndex(b => b.getAttribute('aria-current') === 'true');
      if (event.key === 'Home') items[0].focus();
      else if (event.key === 'End') items[items.length - 1].focus();
      else if (!wasOpen || idx < 0) items[Math.max(0, active)].focus();
      else items[(idx + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus();
    };
    picker.addEventListener('focusout', event => {
      if (event.relatedTarget && !(event.relatedTarget as Element).closest('#mt-heading,#single-heading,#conversation-menu,#delete-dialog') && !picker.contains(event.relatedTarget as Node)) picker.open = false;
    });
    document.addEventListener('pointerdown', event => {
      if (picker.open && !(event.target as Element).closest('#mt-heading,#single-heading,#conversation-menu,#delete-dialog') && !picker.contains(event.target as Node)) picker.open = false;
    });
  }
  const searches = [...document.querySelectorAll<HTMLInputElement>('#side-search, #picker-search')];
  for (const box of searches) {
    box.oninput = () => {
      if (choiceBusy) { box.value = searchQuery; return; }
      searchQuery = box.value.slice(0, 240);
      listRevision = '';
      historyPage = sharedPages() ? deckPage : 0;
      for (const other of searches) other.value = searchQuery;
      stateEpoch++; lastFingerprint = ''; pinnedTarget = null;
      if (!demoMode) {
        window.clearTimeout(searchTimer);
        searchTimer = window.setTimeout(() => void pollNow(), 250);
      }
      render();
    };
  }
  const execFilterBar = document.getElementById('side-exec-filter');
  if (execFilterBar) {
    execFilterBar.onclick = event => {
      const btn = (event.target as Element).closest<HTMLButtonElement>('[data-exec-filter]');
      const next = btn?.dataset.execFilter;
      if (next !== 'all' && next !== 'codex' && next !== 'dsh') return;
      executorFilter = next;
      execFilterBar.querySelectorAll<HTMLButtonElement>('[data-exec-filter]').forEach(b => {
        b.setAttribute('aria-pressed', String(b.dataset.execFilter === executorFilter));
      });
      render();
    };
  }
  const scopes = [...document.querySelectorAll<HTMLButtonElement>('[data-history-scope]')];
  const refreshScopes = scopes.map(scope => bindPicker(scope, () => tr("历史范围"), () => [
    {value:'current', label:tr("当前对话")}, {value:'all', label:tr("全部历史")},
  ]));
  syncHistoryScopes = () => {
    scopes.forEach((scope, i) => {
      scope.value = allHistory ? 'all' : 'current';
      refreshScopes[i]();
    });
  };
  syncHistoryScopes();
  for (const scope of scopes) {
    scope.onchange = () => setHistoryScope(scope.value === 'all');
  }
  const refreshBtn = document.getElementById('refresh-btn');
  if (refreshBtn) {
    refreshBtn.onclick = () => {
      retryAfter = 0;
      refreshBtn.classList.add('spinning');
      setTimeout(() => refreshBtn.classList.remove('spinning'), 520);
      lastFingerprint = '';
      if (demoMode) render();
      else void pollNow();
    };
  }
  const themeBtn = document.getElementById('theme-btn');
  if (themeBtn) {
    themeBtn.onclick = () => {
      const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      userPinnedTheme = next;
      applyTheme(next);
      if (!demoMode) {
        try { localStorage.setItem('ag_cx_theme', next); } catch { /* optional */ }
      }
    };
  }
}

function bindHost(host: App): void {
  host.onclose = () => {
    if (app !== host || !connected) return;
    connected = false;
    settingRequest++;
    choiceBusy = false;
    stateEpoch++;
    setLiveBadge(false, "重连中");
    app = newApp();
    bindHost(app);
  };
  host.onteardown = () => {
    if (host === app) {
      paneDisposed = true;
      syncPanelVisibility();
      paneObserver?.disconnect();
      railObserver?.disconnect();
      observedRails.clear();
      releasePanel?.dispose();
    }
    return {};
  };
  host.ontoolinput = input => {
    const args = input.arguments;
    const methods = args?.monitor_upgrade_followup;
    if (typeof args?.conversation_id === 'string' && methods && typeof methods === 'object') {
      upgradeConversation = args.conversation_id;
      upgradeMethods = new Map(Object.entries(methods).filter((entry): entry is [string, FollowupMode] =>
        entry[1] === 'event' || entry[1] === 'timer'));
    }
    setLiveBadge(true, "同步中");
  };
  host.ontoolresult = (result) => {
    if (host !== app) return;
    if (connected) releasePanel?.opened();
    const receipt = result.structuredContent as Record<string,unknown> | undefined;
    if (!result.isError && receipt && typeof receipt.conversation_id === 'string' && receipt.conversation_id &&
        ((receipt.result_kind === 'dispatch_receipt' && receipt.dispatch_receipt) ||
         (receipt.result_kind === 'dispatch_batch' && Array.isArray(receipt.items)))) {
      if (hostConversation !== receipt.conversation_id) {
        hostConversation = receipt.conversation_id;
        hostCatalogCwd = typeof receipt.catalog_cwd === 'string' ? receipt.catalog_cwd : '';
        stateEpoch++;
        historyConversation = browseOwner = listRevision = '';
        viewedConversation = null;
        allHistory = false;
        historyPage = deckPage = 0;
        pinnedTarget = null;
        earlierEvents.clear();
        ownerPicks.clear();
        document.querySelector<HTMLDialogElement>?.('dialog.native-resume')?.close();
        syncHistoryScopes();
      }
      requestReceiptRefresh();
      return;
    }
    if (result.isError || !isDashboardState(result.structuredContent)) {
      setLiveBadge(false, "重连中");
      return;
    }
    const oldPending = result.structuredContent.pending_choice?.dispatch_id;
    if (oldPending && state.conversation_id === result.structuredContent.conversation_id &&
        (dispatchedChoices.has(oldPending) || confirmingDispatches.has(oldPending)
          || state.pending_choice?.dispatch_id === oldPending && choiceChecks.has(oldPending))) return;
    stateEpoch++;
    if (result.structuredContent.changed === false) {
      applyIncoming(result.structuredContent);
      setLiveBadge(true, "实时同步");
      return;
    }
    // An initial tool result may be restored from host history. Resolve a new
    // pending ID against the live ledger before offering either executor.
    if(hostConversation!==result.structuredContent.conversation_id){
      browseOwner = '';
      homeSelection = null;
      historyPage = deckPage = 0;
      listRevision = '';
      ownerPicks.clear();
      document.querySelector<HTMLDialogElement>?.('dialog.native-resume')?.close();
    }
    hostConversation = result.structuredContent.conversation_id || '';
    if (oldPending && hostConversation && state.pending_choice?.dispatch_id !== oldPending && !choiceChecks.has(oldPending)) {
      choiceChecks.set(oldPending, {conversation:hostConversation, focusOnStart:true});
    }
    const cwd = hostConversation ? result.structuredContent.catalog_cwd || '' : '';
    if (hostCatalogCwd !== cwd) {
      hostCatalogCwd = cwd;
      catalogRequest++;
      const dialog = document.getElementById('model-settings');
      if (dialog) delete dialog.dataset.queried;
    }
    if (hostConversation !== state.conversation_id) earlierEvents.clear();
    allHistory = !hostConversation || !!browseOwner;
    historyConversation = '';
    syncHistoryScopes();
    viewedConversation = null;
    if (!hostConversation) {
      const {sessions, focus_session_id, focus_dispatch_id} = result.structuredContent;
      const target = sessions?.find(s => focus_dispatch_id && matchesDispatch(s, focus_dispatch_id))
        || sessions?.find(s => s.session_id === focus_session_id);
      viewedConversation = target?.conversation_id || null;
    }
    const sameConversation = !!state.conversation_id && state.conversation_id === result.structuredContent.conversation_id;
    choiceBusy = false;
    choiceError = '';
    if (!sameConversation || result.structuredContent.focus_dispatch_id || result.structuredContent.focus_session_id) {
      if (!sameConversation) autoFollow = true;
      pinnedTarget = null;
      runningAtPinRelease = null;
      lastSessionTurnKey = '';
      lastRunningJumpKey = '';
      syncFollowUi();
    }
    applyIncoming(result.structuredContent);
    setLiveBadge(true, "实时同步");
    if (oldPending && choiceChecks.has(oldPending)) void pollNow();
  };
  host.onhostcontextchanged = (ctx) => {
    if (ctx.theme && !userPinnedTheme) applyTheme(ctx.theme);
  };
}

async function boot(): Promise<void> {
  const params = new URLSearchParams(location.search);
  demoMode = params.get('demo') === '1';
  wireLanguage();
  paintQuota = wireQuota();
  wireControls();
  wireEndfieldSidebarToggle();
  if (demoMode) {
    const now = Date.now();
    const context = {
      conversation_id: 'demo',
      cwd: '/workspace/auth-service',
      dispatcher_model: 'gemini-4-high',
      dispatcher_effort: 'high',
      followup_mode: 'event' as const,
    };
    const codex = { ...context, executor: 'codex' as const, model: demoCatalog.codex[0].model, effort: 'high' };
    const dsh = { ...context, executor: 'dsh' as const, model: demoCatalog.dsh[0].model, effort: 'medium' };
    const demo1: Session = {
      ...codex,
      session_id: 'demo-1',
      direction: 'ag_to_codex',
      project: 'auth-service',
      display_title: 'Deduplicate concurrent token refreshes',
      updated_fmt: '2026-11-26 10:15:00',
      updated_ms: now,
      tokens_used: 18320,
      status: 'completed',
      turns: [{
        ...codex,
        turn_id: 'demo-1',
        started_ms: now - 38000,
        started_fmt: '2026-11-26 10:14:22',
        ended_fmt: '2026-11-26 10:15:00',
        duration_s: 38,
        status: 'completed',
        codex_speed: 'fast',
        prompt: 'Refactor token refresh single-flight lock in `src/auth/token_refresh.ts` so concurrent 401 responses share one refresh call, then run `npm test`.',
        final_message: 'Updated `src/auth/token_refresh.ts` with a shared in-flight promise guard and verified all 12 unit tests pass.',
        events: [
          { kind: 'commentary', ts: '10:14', text: 'Inspecting existing token cache and concurrent 401 refresh path.' },
          {
            kind: 'file_change',
            ts: '10:14',
            changes: [{
              path: 'src/auth/token_refresh.ts',
              kind: 'update',
              diff: '@@ -14,4 +14,9 @@\n export async function getValidToken(): Promise<string> {\n   if (cached && cached.expiresAt > Date.now()) return cached.value;\n-  return await fetchFreshToken();\n+  if (!inFlightRefresh) {\n+    inFlightRefresh = fetchFreshToken().finally(() => {\n+      inFlightRefresh = null;\n+    });\n+  }\n+  return await inFlightRefresh;\n }',
            }],
          },
          {
            kind: 'command',
            ts: '10:15',
            cmd: 'npm test -- tests/token_refresh.test.ts',
            exit_code: 0,
            duration_s: 1.8,
            output: 'PASS tests/token_refresh.test.ts\n  ✓ deduplicates concurrent 401 refresh calls (14 ms)\n  ✓ clears in-flight lock after network failure (6 ms)\nTests: 12 passed, 12 total',
          },
        ],
        files: [{ path: 'src/auth/token_refresh.ts', kind: 'update' }],
        cmd_count: 1,
        codex_context: {used: 18320, window: 128000, updated_ms: now},
        tokens: { input: 15200, cached: 12400, output: 3120, reasoning: 640, total: 18320, scope: 'turn' },
      }],
    };
    const demo2: Session = {
      ...dsh,
      session_id: 'demo-2',
      direction: 'ag_to_dsh',
      project: 'auth-service',
      display_title: 'Cover session cookie edge cases',
      updated_fmt: '2026-11-26 10:10:10',
      updated_ms: now - 290000,
      tokens_used: 9640,
      status: 'completed',
      turns: [{
        ...dsh,
        turn_id: 'demo-2',
        started_ms: now - 314000,
        started_fmt: '2026-11-26 10:09:46',
        ended_fmt: '2026-11-26 10:10:10',
        duration_s: 24,
        status: 'completed',
        prompt: 'Cover empty and duplicate session cookies in `tests/session_cookie.test.ts`, then run the cookie test suite.',
        final_message: 'Added regression tests for empty and duplicate session cookies. All 8 session cookie tests passed.',
        events: [
          { kind: 'commentary', ts: '10:09', text: 'The parser rejects ambiguous sessions. I’ll cover empty values and duplicate keys in the existing suite.' },
          {
            kind: 'file_change',
            ts: '10:10',
            changes: [{
              path: 'tests/session_cookie.test.ts',
              kind: 'update',
              diff: '@@ -22,2 +22,10 @@\n     expect(readSessionCookie("other=1")).toBeNull();\n   });\n+\n+  it("rejects an empty session cookie", () => {\n+    expect(readSessionCookie("session=")).toBeNull();\n+  });\n+\n+  it("rejects duplicate session cookies", () => {\n+    expect(readSessionCookie("session=first; session=second")).toBeNull();\n+  });',
            }],
          },
          {
            kind: 'command',
            ts: '10:10',
            cmd: 'npm test -- tests/session_cookie.test.ts',
            exit_code: 0,
            duration_s: 1.2,
            output: 'PASS tests/session_cookie.test.ts\n  ✓ rejects an empty session cookie\n  ✓ rejects duplicate session cookies\nTests: 8 passed, 8 total',
          },
        ],
        files: [{ path: 'tests/session_cookie.test.ts', kind: 'update' }],
        cmd_count: 1,
        tokens: { input: 8100, cached: 6480, output: 1540, total: 9640, scope: 'turn' },
      }],
    };
    const locale = params.get('lang');
    const demoLanguage = locale === 'en' ? 'en' : 'zh-CN';
    const sessions = [demo1, demo2];
    state = {
      conversation_id: context.conversation_id,
      followup_mode: context.followup_mode,
      workspace_mode: 'worktree',
      route_executor: 'codex',
      executors: { codex: { available: true, label: 'Codex' }, dsh: { available: true, label: 'DSH' } },
      configured_fast: false,
      next_codex_speed: 'fast',
      codex_model_policy: 'allow_override',
      dsh_model_policy: 'allow_override',
      default_codex_model: codex.model,
      default_dsh_model: dsh.model,
      next_codex_effort: codex.effort,
      next_dsh_effort: dsh.effort,
      dsh_allow_subagents: true,
      language: demoLanguage,
      sessions,
    };
    for (const session of sessions) {
      const key = `${rowKey(session)}:${session.turns[0].turn_id}`;
      userToggledTraces.set(`${key}:trace`, true);
      taskLogDetails.set(rowKey(session), {open: [`${key}:ev:1:f:0`, `${key}:ev:2`], inner: new Map()});
    }
    translateShell(demoLanguage);
    syncHistoryScopes();
    applyTheme(params.get('theme') === 'dark' ? 'dark' : 'light');
    setLiveBadge(true, '演示模式');
    render();
    playEndfieldIntro();
    return;
  }
  render();
  releasePanel = wireUpdates(updateRequest);
  const releaseDialog = document.getElementById('release-dialog')!;
  releaseDialog.onclose = () => { if (state.pending_choice) render(); };
  const releaseLink = document.getElementById('release-link') as HTMLAnchorElement;
  releaseLink.onclick = event => {
    if (!app?.getHostCapabilities()?.openLinks) return;
    event.preventDefault();
    void app.openLink({url: releaseLink.href}).then(result => {
      if (result.isError) window.open(releaseLink.href, '_blank', 'noopener,noreferrer');
    }, () => window.open(releaseLink.href, '_blank', 'noopener,noreferrer'));
  };

  try {
    const saved = localStorage.getItem('ag_cx_theme');
    if (saved === 'dark' || saved === 'light') userPinnedTheme = saved;
  } catch { /* The host may disable embedded storage. */ }
  if (userPinnedTheme) applyTheme(userPinnedTheme);
  if (isWebMode) {
    releasePanel.opened();
    if (!userPinnedTheme) applyTheme('light');
    if (!state.sessions || !state.sessions.length) {
      await pollNow();
    }
  } else if (app) {
    bindHost(app);
    setLiveBadge(false, "连接中");
    await pollNow();
  }

  startPanelTimers();
  playEndfieldIntro();
}

void boot();
