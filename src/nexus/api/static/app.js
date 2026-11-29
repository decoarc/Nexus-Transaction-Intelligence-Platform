"use strict";

const REPO_BENCH =
  "https://github.com/decoarc/Nexus-Transaction-Intelligence-Platform/blob/main/docs/results/bench-graph.md";
const NOTE =
  "Dados sintéticos: o gerador sabe quais casos plantou, e o selo compara o alerta com esse gabarito.";
const CASE_TYPES = {
  cycle: "anel",
  smurfing: "smurfing",
  burst: "rajada",
  shared_device: "dispositivo compartilhado",
  shared_identifier: "identificador compartilhado",
};
const ROLES = { member: "membro", collector: "coletor", source: "origem", actor: "autor" };
const money = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });
const state = { rule: null, cursor: null, selected: null, cy: null, token: 0 };

const $ = (id) => document.getElementById(id);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "text") node.textContent = value;
    else if (key === "class") node.className = value;
    else node.setAttribute(key, value);
  }
  node.append(...children);
  return node;
}

async function api(path, params = {}) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "") query.set(key, value);
  }
  const qs = query.toString();
  const response = await fetch(qs ? `${path}?${qs}` : path);
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return response.json();
}

const shortId = (uuid) => uuid.slice(0, 8);
const formatDate = (iso) => new Date(iso).toLocaleDateString("pt-BR", { timeZone: "UTC" });
const pct = (value) => (value === null ? "—" : `${Math.round(value * 100)}%`);

function badgeText(truth) {
  if (!truth) return null;
  const type = CASE_TYPES[truth.case_type] || truth.case_type;
  const role = ROLES[truth.role] || truth.role;
  switch (truth.state) {
    case "hit": return `fraude plantada: ${type} (${role})`;
    case "other_case": return `em outro cenário: ${type}`;
    case "family": return "falso positivo: família no mesmo endereço";
    case "false_positive": return "falso positivo";
    default: return null;
  }
}

function badge(truth) {
  const text = badgeText(truth);
  return text ? el("span", { class: `badge badge-${truth.state}`, text }) : null;
}

// --- cabeçalho e faixa de regras ---

async function loadStats() {
  const s = await api("/stats");
  const n = (v) => v.toLocaleString("pt-BR");
  $("stats").textContent =
    `${n(s.customer_accounts)} contas de clientes · ${n(s.transfers)} transferências · ${n(s.alerts)} alertas`;
}

function ruleItem(rule) {
  const unit = rule.unit === "customer" ? "por cliente" : "por conta";
  const metrics = `P ${pct(rule.precision)} · R ${pct(rule.recall)} ${unit}`;
  const button = el("button", {
    type: "button", class: "rule", title: rule.description,
    "data-rule": rule.code, "aria-pressed": String(state.rule === rule.code),
  }, el("b", { text: rule.code }), el("small", { text: `${rule.alerts} alertas` }),
  document.createElement("br"), el("small", { text: metrics }));
  button.addEventListener("click", () => {
    state.rule = state.rule === rule.code ? null : rule.code;
    markActiveRule();
    reloadList();
  });
  return el("li", {}, button);
}

function markActiveRule() {
  for (const b of document.querySelectorAll("#rules .rule")) {
    b.setAttribute("aria-pressed", String(b.dataset.rule === state.rule));
  }
}

async function loadRules() {
  const rules = await api("/rules");
  $("rules").replaceChildren(...rules.map(ruleItem));
}

// --- lista ---

function listParams() {
  const day = (id, time) => ($(id).value ? `${$(id).value}T${time}Z` : null);
  return {
    rule: state.rule, status: $("status").value, limit: 50, cursor: state.cursor,
    window_from: day("from", "00:00:00"), window_to: day("to", "23:59:59"),
  };
}

function alertRow(alert) {
  const li = el("li", { tabindex: "0", "data-alert-id": String(alert.id) },
    el("div", { class: "row-main" },
      el("b", { text: alert.rule }),
      el("span", { text: shortId(alert.account_id) }),
      el("span", { text: formatDate(alert.window_start) }),
      el("span", { class: `sev sev-${alert.severity}`, text: alert.severity })));
  const tag = badge(alert.ground_truth);
  if (tag) li.append(tag);
  if (state.selected === alert.id) li.setAttribute("aria-current", "true");
  const open = () => selectAlert(alert.id);
  li.addEventListener("click", open);
  li.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); }
  });
  return li;
}

const hasFilters = () => Boolean(state.rule || $("status").value || $("from").value || $("to").value);

async function loadPage(append) {
  const page = await api("/alerts", listParams());
  const rows = page.items.map(alertRow);
  if (append) $("alerts").append(...rows);
  else $("alerts").replaceChildren(...rows);
  state.cursor = page.next_cursor;
  $("more").hidden = !page.next_cursor;
  const empty = $("list-empty");
  empty.hidden = $("alerts").children.length > 0;
  if (!empty.hidden) {
    empty.textContent = hasFilters()
      ? "Nenhum alerta com esses filtros."
      : "Nenhum alerta. Rode `uv run poe demo` e recarregue.";
  }
}

function reloadList() {
  state.cursor = null;
  return loadPage(false).catch(showError);
}

// --- detalhe ---

function intro() {
  $("detail").replaceChildren(
    el("h2", { text: "Detecção de fraude em transferências" }),
    el("p", { text:
      "O Nexus é um livro-razão de transferências com regras de risco que geram alertas, " +
      "e um grafo de contas, dispositivos e identificadores para investigá-los." }),
    el("p", { text: NOTE, class: "note" }),
    el("p", { text: "Escolha um alerta à esquerda." }),
  );
}

function transferPhrase(t) {
  return `${money.format(t.amount_cents / 100)} de ${shortId(t.source_account_id)} ` +
    `para ${shortId(t.destination_account_id)} em ${formatDate(t.created_at)}`;
}

const plural = (n, one, many) => `${n.toLocaleString("pt-BR")} ${n === 1 ? one : many}`;
const SUMMARY_LABELS = {
  ring_length: (n) => `anel de ${plural(n, "conta", "contas")}`,
  group_customers: (n) => plural(n, "cliente", "clientes"),
  count: (n) => plural(n, "transferência", "transferências"),
  transfers: (n) => plural(n, "transferência", "transferências"),
  distinct_sources: (n) => plural(n, "origem", "origens"),
  sum_cents: (n) => `total ${money.format(n / 100)}`,
};
const summaryPhrase = (summary) =>
  Object.entries(summary || {})
    .filter(([key]) => key in SUMMARY_LABELS)
    .map(([key, value]) => SUMMARY_LABELS[key](value))
    .join(" · ");

const accountList = (accounts) => accounts.map(shortId).join(", ") || "nenhuma";
const customersNote = (n) => (n === null || n === undefined ? "" : ` (${n} clientes)`);

function evidencePhrases(ev) {
  switch (ev.type) {
    case "transfer":
      return ev.transfers.map((t) => `Transferência de ${transferPhrase(t)}.`);
    case "path": {
      const route = ev.accounts.length ? `Caminho ${ev.accounts.map(shortId).join(" → ")}. ` : "";
      const hops = ev.transfers.map(transferPhrase).join("; ");
      return [`${route}${hops}${hops ? "." : ""}`.trim()];
    }
    case "device":
      return [`Dispositivo compartilhado ${ev.device}${customersNote(ev.group_customers)}; ` +
        `outras contas: ${accountList(ev.accounts)}.`];
    case "identifier":
      return [`Identificador compartilhado (${ev.identifier_type})` +
        `${customersNote(ev.group_customers)}; outras contas: ${accountList(ev.accounts)}.`];
    case "account":
      return [summaryPhrase(ev.summary)];
    default:
      return [];
  }
}

function detailView(detail) {
  const head = `#${detail.id} · ${detail.rule} v${detail.rule_version} · ` +
    `${formatDate(detail.window_start)} · ${detail.severity} · ${detail.status}`;
  const phrases = detail.evidence.flatMap(evidencePhrases).filter(Boolean);
  const nodes = [el("h2", { text: head })];
  const tag = badge(detail.ground_truth);
  if (tag) nodes.push(el("p", {}, tag));
  nodes.push(el("p", { class: "note", text: NOTE }));
  nodes.push(el("ul", { class: "evidence" }, ...phrases.map((p) => el("li", { text: p }))));
  nodes.push(el("div", { id: "graph", role: "img", "aria-label": "Grafo da vizinhança do alerta" }));
  nodes.push(el("p", { id: "graph-meta", class: "graph-meta muted" }));
  nodes.push(el("p", {}, el("a", {
    href: REPO_BENCH, target: "_blank", rel: "noopener",
    text: "esta vizinhança também foi escrita em GQL → benchmark 5",
  })));
  $("detail").replaceChildren(...nodes);
}

const GRAPH_STYLE = [
  { selector: "node", style: {
    label: "data(label)", "font-size": 11, "background-color": "#7d8fa6", color: "#1d2430",
    "text-valign": "bottom", "text-margin-y": 3, width: 22, height: 22 } },
  { selector: "node[type = 'Customer']",
    style: { shape: "round-rectangle", "background-color": "#a9b6c8" } },
  { selector: "node[type = 'Device']", style: { shape: "rectangle", "background-color": "#6b7f99" } },
  { selector: "node[type = 'Identifier']",
    style: { shape: "hexagon", "background-color": "#8a8fb0" } },
  { selector: "node[?highlight]",
    style: { "background-color": "#c62828", "border-width": 2, "border-color": "#7f1212" } },
  { selector: "edge", style: {
    width: 1.5, "line-color": "#b4bdcb", "target-arrow-color": "#b4bdcb",
    "target-arrow-shape": "triangle", "curve-style": "bezier" } },
  { selector: "edge[type != 'Transfers']",
    style: { "target-arrow-shape": "none", "line-style": "dashed" } },
  { selector: "edge[?highlight]",
    style: { width: 3, "line-color": "#c62828", "target-arrow-color": "#c62828" } },
];

function drawGraph(graph) {
  if (state.cy) state.cy.destroy();
  const elements = [
    ...graph.nodes.map((n) => ({
      data: { id: n.id, label: n.label, type: n.type, highlight: n.highlight },
    })),
    ...graph.edges.map((e, i) => ({
      data: { id: `e${i}`, source: e.source, target: e.target, type: e.type, highlight: e.highlight },
    })),
  ];
  state.cy = cytoscape({
    container: $("graph"), elements, style: GRAPH_STYLE, layout: { name: "cose", animate: false },
  });
  $("graph-meta").textContent = graph.truncated
    ? `mostrando ${graph.nodes.length} de ${graph.total_nodes}`
    : `${graph.nodes.length} nós`;
}

async function selectAlert(id) {
  state.selected = id;
  const token = ++state.token;
  for (const li of $("alerts").children) {
    if (li.dataset.alertId === String(id)) li.setAttribute("aria-current", "true");
    else li.removeAttribute("aria-current");
  }
  try {
    const [detail, graph] = await Promise.all([api(`/alerts/${id}`), api(`/alerts/${id}/graph`)]);
    if (token !== state.token) return;
    detailView(detail);
    drawGraph(graph);
  } catch (error) {
    if (token === state.token) showError(error);
  }
}

function showError(error) {
  console.error(error);
  $("detail").replaceChildren(el("p", { text: "Não foi possível carregar os dados da API." }));
}

async function init() {
  intro();
  $("status").addEventListener("change", reloadList);
  $("from").addEventListener("change", reloadList);
  $("to").addEventListener("change", reloadList);
  $("more").addEventListener("click", () => loadPage(true).catch(showError));
  await Promise.all([loadStats(), loadRules(), reloadList()]).catch(showError);
}

init();
