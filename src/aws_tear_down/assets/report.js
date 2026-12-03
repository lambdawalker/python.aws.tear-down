(() => {
  "use strict";

  const DEFAULT_PAGE_SIZE = 48;
  const PAGE_SIZE_KEY = "aws-inventory.resources-per-page";
  const byId = (id) => document.getElementById(id);
  const localToken = document.querySelector('meta[name="aws-inventory-token"]');
  const ui = Object.fromEntries([
    "open-file", "file", "import-error", "welcome", "welcome-message", "dashboard", "heading", "sample", "account",
    "header-account", "header-account-id",
    "resource-count", "type-count", "region-count", "not-deletable-count", "not-deletable-note",
    "issues", "filters", "search",
    "sort", "sort-ascending", "sort-descending", "from", "through", "date-state", "dates-toggle", "dates-active", "date-filters",
    "region-search", "region-options", "region-active", "region-clear", "region-resize",
    "type-search", "type-options", "type-active", "type-clear", "type-resize",
    "result-count", "results-heading", "view-table", "view-grid",
    "settings-open", "settings-dialog", "settings-form", "settings-close", "page-size",
    "selection", "selected-total", "select-page", "select-page-all", "clear-selection", "delete-selection", "delete-results",
    "delete-results-title", "delete-results-summary", "delete-results-list", "dismiss-delete-results", "rescan-delete-results",
    "cards", "card", "table-wrap", "table-body", "row", "empty", "empty-message", "previous", "page",
    "next", "details", "detail-title", "detail-content", "resource-actions",
    "local-scan", "scan-controls", "aws-profile", "scan", "scan-label", "reload-profiles", "scan-status",
    "check-delete-permissions", "permission-status",
    "scan-error", "scan-error-message", "scan-diagnostic", "sso-recovery", "sso-login", "sso-login-note",
    "scan-context", "scan-profile", "delete-dialog", "delete-title", "delete-close", "delete-form",
    "delete-target", "delete-identifier", "delete-confirmation", "delete-confirmation-label", "delete-validation",
    "delete-error", "delete-submit",
  ].map((id) => [id, byId(id)]));
  const number = new Intl.NumberFormat("en");
  const date = new Intl.DateTimeFormat("en", {
    day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
  });
  const compare = new Intl.Collator("en", { numeric: true, sensitivity: "base" }).compare;
  const regionLabels = new Map([["@global", "Global"], ["@unknown", "Unknown region"]]);
  const regionLabel = (region) => regionLabels.get(region) ?? region;
  const deletionLabels = new Map([
    ["requested", "Deletion requested"], ["failed", "Failed"],
    ["unverified", "Unverified"], ["skipped", "Skipped"],
  ]);
  const permissionLabels = new Map([
    ["allowed", "Policy allows"], ["denied", "Policy denied"], ["unknown", "Permission unverified"],
  ]);

  // Original, compact line symbols for service families.
  const glyphs = {
    compute: ["#bb520e", "M6 6h12v12H6z M9 9h6v6H9z M9 3v3m6-3v3M9 18v3m6-3v3M3 9h3m-3 6h3m12-6h3m-3 6h3"],
    lambda: ["#b95113", "M5 5h5l7 14h3M12 10l-6 9H3"],
    storage: ["#427b37", "M5 7.5 7 19h10l2-11.5 M19 7.5c0 1.4-3.1 2.5-7 2.5s-7-1.1-7-2.5S8.1 5 12 5s7 1.1 7 2.5Z"],
    database: ["#4068ac", "M5 7.5v9c0 1.6 3.1 3 7 3s7-1.4 7-3v-9M19 7.5c0 1.6-3.1 3-7 3s-7-1.4-7-3 3.1-3 7-3 7 1.4 7 3Zm0 4.5c0 1.6-3.1 3-7 3s-7-1.4-7-3"],
    network: ["#6a50a2", "M12 8v8M5 12h14M8 12a3 3 0 1 0-6 0 3 3 0 0 0 6 0Zm14 0a3 3 0 1 0-6 0 3 3 0 0 0 6 0ZM15 5a3 3 0 1 0-6 0 3 3 0 0 0 6 0Zm0 14a3 3 0 1 0-6 0 3 3 0 0 0 6 0Z"],
    security: ["#a53e56", "M7 11V8a5 5 0 0 1 10 0v3M5 11h14v9H5zM12 14.5v2"],
    integration: ["#a24675", "M4 6h16v12H4z M4 7l8 6 8-6"],
    monitoring: ["#a44871", "M4 5v14h16M7 15l4-5 3 3 5-6"],
    platform: ["#48688b", "m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Zm0 9 8-4.5M12 12 4 7.5m8 4.5v9"],
  };
  const serviceIcons = new Map([
    ["ec2", "compute"], ["ecs", "compute"], ["eks", "compute"], ["autoscaling", "compute"],
    ["lambda", "lambda"], ["s3", "storage"], ["s3express", "storage"], ["efs", "storage"],
    ["fsx", "storage"], ["backup", "storage"], ["dynamodb", "database"], ["rds", "database"],
    ["neptune", "database"], ["docdb", "database"], ["elasticache", "database"],
    ["redshift", "database"], ["opensearchservice", "database"], ["es", "database"],
    ["apigateway", "network"], ["apigatewayv2", "network"], ["route53", "network"],
    ["cloudfront", "network"], ["elasticloadbalancing", "network"],
    ["elasticloadbalancingv2", "network"], ["iam", "security"], ["kms", "security"],
    ["secretsmanager", "security"], ["cognito", "security"], ["acm", "security"],
    ["certificatemanager", "security"], ["sqs", "integration"], ["sns", "integration"],
    ["ses", "integration"], ["events", "integration"], ["eventbridge", "integration"],
    ["logs", "monitoring"], ["cloudwatch", "monitoring"], ["cloudtrail", "monitoring"],
  ]);
  const vpcNetwork = /^(vpc|vpcendpoint|subnet|securitygroup|routetable|internetgateway|natgateway|networkinterface|networkacl)$/;
  const typeLabels = new Map([
    ["AWS::Logs::LogGroup", "Log group"], ["AWS::IAM::Role", "IAM role"],
    ["AWS::S3::Bucket", "S3 bucket"], ["AWS::ApiGateway::RestApi", "API Gateway"],
    ["AWS::Lambda::Function", "Lambda function"], ["AWS::EC2::SecurityGroup", "Security group"],
    ["AWS::DynamoDB::Table", "DynamoDB table"], ["AWS::SNS::Topic", "SNS topic"],
    ["AWS::SQS::Queue", "SQS queue"], ["AWS::Events::Rule", "EventBridge rule"],
  ]);
  const facets = {
    region: { selected: new Set(), options: [] },
    type: { selected: new Set(), options: [] },
  };

  let report = null;
  let resources = [];
  let visibleResources = [];
  let view = "table";
  const selection = new Set();
  const sortDirections = new Map();
  let pageSize = loadPageSize();
  let currentPage = 0;
  let importVersion = 0;
  let profilesReady = false;
  let scanBusy = false;
  let ssoBusy = false;
  let ssoRecovery = null;
  let liveScan = null;
  let scanValid = false;
  let pendingDeletion = null;
  let deleteBusy = false;
  let permissionBusy = false;
  let detailItem = null;

  function validPageSize(size) {
    const input = ui["page-size"];
    return Number.isInteger(size) && size >= Number(input.min) && size <= Number(input.max);
  }

  function loadPageSize() {
    try {
      const stored = Number(localStorage.getItem(PAGE_SIZE_KEY));
      if (validPageSize(stored)) return stored;
    } catch {
      // Storage may be unavailable for offline reports.
    }
    return DEFAULT_PAGE_SIZE;
  }

  function applyPageSize(event) {
    event.preventDefault();
    const next = ui["page-size"].valueAsNumber;
    if (!validPageSize(next)) return;
    if (next !== pageSize) {
      currentPage = Math.floor(currentPage * pageSize / next);
      pageSize = next;
      try {
        localStorage.setItem(PAGE_SIZE_KEY, String(next));
      } catch {
        // Keep the new size in the current dashboard even without storage.
      }
      render();
    }
    ui["settings-dialog"].close();
  }

  function validate(inventory) {
    if (
      !inventory || typeof inventory !== "object" ||
      typeof inventory.account_id !== "string" || !Array.isArray(inventory.resources) ||
      !inventory.resources.every((item) => item && typeof item.resource_type === "string" &&
        typeof item.resource_id === "string")
    ) {
      throw new Error("Choose a JSON inventory produced by aws-inventory.");
    }
    return inventory;
  }

  function normalize(row, live) {
    const type = row.resource_type;
    const kind = type.toLowerCase().replace(/[-_]/g, "");
    const [service, subtype] = kind.startsWith("aws::") ?
      kind.slice(5).split("::") : kind.split(":");
    const icon = service === "ec2" && vpcNetwork.test(subtype) ?
      "network" : serviceIcons.get(service) ?? "platform";
    const bucket = kind === "aws::s3::bucket" || kind === "s3:bucket";
    const region = row.region || (bucket ? "@unknown" : "@global");
    const arn = typeof row.arn === "string" ? row.arn : "";
    const path = row.resource_id.startsWith("arn:") ?
      row.resource_id.split(":").slice(5).join(":") : row.resource_id;
    const name = (typeof row.name === "string" && row.name.trim()) ||
      path.split("/").filter(Boolean).pop() || row.resource_id;
    const timestamp = typeof row.created_at === "string" &&
      /^\d{4}-\d{2}-\d{2}(?:T|$)/.test(row.created_at) ? Date.parse(row.created_at) : NaN;
    const created = Number.isFinite(timestamp) ? new Date(timestamp) : null;
    const deletion = live && row.delete && ["id", "confirmation", "effect"].every((key) =>
      typeof row.delete[key] === "string" && row.delete[key] !== "") ? row.delete : null;
    return {
      arn, icon, name, region, type, created, deletion, deletionResult: null, permission: null,
      day: created ? created.toISOString().slice(0, 10) : "",
      id: row.resource_id,
      sources: Array.isArray(row.sources) ? row.sources.filter((source) => typeof source === "string") : [],
      searchable: [name, type, row.resource_id, arn, regionLabel(region)].join(" ").toLowerCase(),
    };
  }

  function typeLabel(type) {
    const [provider, service, kind] = type.split("::");
    if (provider !== "AWS" || !service || !kind) return type;
    const words = kind.replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2").replace(/([a-z0-9])([A-Z])/g, "$1 $2");
    return typeLabels.get(type) ?? `${service} ${words}`;
  }

  function buildFacet(kind, labelFor) {
    const facet = facets[kind];
    const entries = new Map();
    for (const item of resources) {
      const value = item[kind];
      if (!entries.has(value)) entries.set(value, { value, label: labelFor(value), count: 0, icon: item.icon });
      entries.get(value).count += 1;
    }
    const sorted = [...entries.values()].sort((a, b) => b.count - a.count || compare(a.label, b.label));
    facet.options = sorted.map(({ value, label, count, icon }) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "facet-option";
      button.title = kind === "type" ? value : label;
      button.setAttribute("aria-label", `${label} (${number.format(count)})`);
      if (kind === "type") {
        const symbol = document.createElement("span");
        symbol.className = "service-icon";
        symbol.setAttribute("aria-hidden", "true");
        iconFor(symbol, icon);
        button.append(symbol);
      }
      const text = document.createElement("span");
      text.className = "facet-option-label";
      text.textContent = label;
      const total = document.createElement("span");
      total.className = "facet-option-count";
      total.textContent = number.format(count);
      button.append(text, total);
      button.addEventListener("click", () => {
        if (facet.selected.has(value)) facet.selected.delete(value);
        else facet.selected.add(value);
        updateFacet(kind);
        currentPage = 0;
        render();
      });
      return { button, value, searchable: `${label} ${value}`.toLowerCase() };
    });
    facet.empty = document.createElement("p");
    facet.empty.className = "facet-empty";
    facet.empty.textContent = kind === "region" ? "No matching regions" : "No matching resource types";
    ui[`${kind}-options`].replaceChildren(...facet.options.map(({ button }) => button), facet.empty);
  }

  function updateFacet(kind) {
    const { selected, options, empty } = facets[kind];
    const query = ui[`${kind}-search`].value.trim().toLowerCase();
    let hasMatch = false;
    for (const { button, value, searchable } of options) {
      button.hidden = !searchable.includes(query);
      button.setAttribute("aria-pressed", String(selected.has(value)));
      hasMatch ||= !button.hidden;
    }
    if (empty) empty.hidden = hasMatch;
    const badge = ui[`${kind}-active`];
    badge.hidden = selected.size === 0;
    badge.textContent = `${number.format(selected.size)} active`;
    ui[`${kind}-clear`].disabled = selected.size === 0;
  }

  function enableFacetResize(options, handle) {
    const minHeight = Number.parseFloat(getComputedStyle(options).minHeight);
    const maxHeight = 720;
    const step = 24;
    let drag = null;

    handle.setAttribute("aria-valuemin", minHeight);
    handle.setAttribute("aria-valuemax", maxHeight);
    new ResizeObserver(() => {
      const height = options.offsetHeight;
      if (!height) return;
      handle.setAttribute("aria-valuenow", height);
      handle.setAttribute("aria-valuetext", `${height} pixels tall`);
    }).observe(options);

    function resize(height) {
      const clamped = Math.min(maxHeight, Math.max(minHeight, height));
      options.style.setProperty("--facet-height", `${clamped}px`);
    }

    handle.addEventListener("pointerdown", (event) => {
      if (!event.isPrimary || event.button !== 0) return;
      event.preventDefault();
      handle.focus({ preventScroll: true });
      drag = { pointerId: event.pointerId, y: event.clientY, height: options.offsetHeight };
      handle.setPointerCapture(event.pointerId);
    });
    handle.addEventListener("pointermove", (event) => {
      if (drag?.pointerId === event.pointerId) resize(drag.height + event.clientY - drag.y);
    });
    handle.addEventListener("lostpointercapture", () => { drag = null; });

    handle.addEventListener("keydown", (event) => {
      const height = options.offsetHeight;
      const sizes = {
        ArrowUp: height - step,
        ArrowDown: height + step,
        Home: minHeight,
        End: maxHeight,
      };
      if (!Object.hasOwn(sizes, event.key)) return;
      event.preventDefault();
      resize(sizes[event.key]);
      handle.scrollIntoView({ block: "nearest" });
    });
  }

  function useReport(inventory, scan = null) {
    const nextReport = validate(inventory);
    const nextResources = nextReport.resources.map((row) => normalize(row, scan !== null));
    report = nextReport;
    resources = nextResources;
    liveScan = scan;
    scanValid = scan !== null;
    selection.clear();
    ui["permission-status"].textContent = "";
    ui["delete-results"].hidden = true;
    ui["delete-results-list"].replaceChildren();
    buildFacet("region", regionLabel);
    buildFacet("type", typeLabel);
    ui.account.textContent = report.account_id;
    ui["header-account-id"].textContent = report.account_id;
    ui["header-account"].hidden = false;
    ui["scan-context"].hidden = !liveScan;
    ui["scan-profile"].textContent = liveScan ? profileLabel(liveScan.profile) : "";
    ui.sample.hidden = report.demo !== true;
    ui["resource-count"].textContent = number.format(resources.length);
    ui["type-count"].textContent = number.format(facets.type.options.length);
    ui["region-count"].textContent = number.format(
      Array.isArray(report.regions) ? new Set(report.regions).size :
        new Set(resources.map((item) => item.region).filter((region) => !regionLabels.has(region))).size,
    );
    const issues = Array.isArray(report.issues) ? report.issues.length : 0;
    const partial = report.partial === true || issues > 0;
    ui.issues.classList.toggle("partial", partial);
    ui.issues.textContent = issues ? number.format(issues) + (issues === 1 ? " issue" : " issues") :
      partial ? "Partial scan" : "No reported issues";
    ui.welcome.hidden = true;
    ui.dashboard.hidden = false;
    updateDeletionMetric();
    ui.filters.reset();
    render();
  }

  function deletionRank(item, active) {
    if (!active || !hasDeleteAction(item)) return 3;
    if (item.permission === "denied") return 2;
    return item.permission === "allowed" ? 0 : 1;
  }

  function sortDirectionFor(sort) {
    return sortDirections.get(sort) ?? (sort === "date" ? "desc" : "asc");
  }

  function setSortDirection(direction) {
    const sort = ui.sort.value;
    if (direction === sortDirectionFor(sort)) return;
    sortDirections.set(sort, direction);
    currentPage = 0;
    render();
  }

  function sortItems(a, b, sort, direction, active) {
    let order = 0;
    if (sort === "date") {
      if ((a.created === null) !== (b.created === null)) return a.created === null ? 1 : -1;
      if (a.created && b.created) order = a.created - b.created;
    } else if (sort === "type") {
      order = compare(a.type, b.type);
    } else if (sort === "region") {
      order = compare(regionLabel(a.region), regionLabel(b.region));
    } else if (sort === "delete") {
      order = deletionRank(a, active) - deletionRank(b, active);
    } else if (sort === "name") {
      order = compare(a.name, b.name);
    }
    return order * (direction === "desc" ? -1 : 1) ||
      compare(a.name, b.name) || compare(a.type, b.type) || compare(a.id, b.id);
  }

  function render() {
    if (!report) return;
    const terms = ui.search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const minDay = ui.from.value;
    const maxDay = ui.through.value;
    const dateState = ui["date-state"].value;
    const dateCount = [minDay, maxDay, dateState].filter(Boolean).length;
    ui["dates-active"].hidden = dateCount === 0;
    ui["dates-active"].textContent = number.format(dateCount);
    const sort = ui.sort.value;
    const direction = sortDirectionFor(sort);
    ui["sort-ascending"].setAttribute("aria-pressed", String(direction === "asc"));
    ui["sort-descending"].setAttribute("aria-pressed", String(direction === "desc"));
    const active = canUseScan(liveScan);
    const reversed = minDay && maxDay && minDay > maxDay;
    const matches = reversed ? [] : resources.filter((item) =>
      (!facets.type.selected.size || facets.type.selected.has(item.type)) &&
      (!facets.region.selected.size || facets.region.selected.has(item.region)) &&
      (!dateState || (dateState === "known") === Boolean(item.created)) &&
      (!minDay || (item.day && item.day >= minDay)) &&
      (!maxDay || (item.day && item.day <= maxDay)) &&
      terms.every((term) => item.searchable.includes(term))
    ).sort((a, b) => sortItems(a, b, sort, direction, active));
    const pages = Math.ceil(matches.length / pageSize);
    currentPage = Math.max(0, Math.min(currentPage, pages - 1));
    const start = currentPage * pageSize;
    const end = Math.min(start + pageSize, matches.length);
    const table = view === "table";
    ui["table-wrap"].hidden = !table || matches.length === 0;
    ui.cards.hidden = table || matches.length === 0;
    visibleResources = matches.slice(start, end).map((item) => makeResource(item, table));
    const container = table ? ui["table-body"] : ui.cards;
    container.replaceChildren(...visibleResources.map(({ element }) => element));
    updateSelectionControls();
    ui.empty.hidden = matches.length !== 0;
    ui["empty-message"].textContent = reversed ? "The start date must be on or before the end date." :
      resources.length ? "Change the filters to see more resources." : "This inventory contains no resources.";
    const shown = matches.length ?
      `Showing ${number.format(start + 1)}–${number.format(end)} of ${number.format(matches.length)}` :
      "0 results";
    ui["result-count"].textContent = matches.length === resources.length ?
      shown : `${shown} · ${number.format(resources.length)} total`;
    ui.previous.disabled = currentPage === 0;
    ui.next.disabled = currentPage + 1 >= pages;
    ui.page.textContent = `Page ${number.format(pages ? currentPage + 1 : 0)} of ${number.format(pages)}`;
  }

  function setView(next) {
    if (view === next) return;
    const previous = view === "table" ? ui["table-body"] : ui.cards;
    previous.replaceChildren();
    view = next;
    ui["view-table"].setAttribute("aria-pressed", String(next === "table"));
    ui["view-grid"].setAttribute("aria-pressed", String(next === "grid"));
    render();
  }

  function toggleDates(expanded) {
    ui["date-filters"].hidden = !expanded;
    ui["dates-toggle"].setAttribute("aria-expanded", String(expanded));
  }

  function iconFor(container, key) {
    const [color, path] = glyphs[key];
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    const strokes = document.createElementNS(svg.namespaceURI, "path");
    strokes.setAttribute("d", path);
    strokes.setAttribute("fill", "none");
    strokes.setAttribute("stroke", "currentColor");
    strokes.setAttribute("stroke-width", "1.6");
    strokes.setAttribute("stroke-linecap", "round");
    strokes.setAttribute("stroke-linejoin", "round");
    svg.append(strokes);
    container.style.setProperty("--service", color);
    container.append(svg);
  }

  function makeResource(item, row) {
    const prefix = row ? "row" : "card";
    const element = ui[prefix].content.firstElementChild.cloneNode(true);
    const control = element.querySelector(row ? ".row-select" : ".card");
    const info = element.querySelector(`.${prefix}-info`);
    const badge = element.querySelector(`.${prefix}-deletion-status`);
    const name = element.querySelector(`.${prefix}-name`);
    const created = element.querySelector(`.${prefix}-date`);
    name.textContent = item.name;
    name.title = item.name;
    element.querySelector(`.${prefix}-type`).textContent = item.type;
    element.querySelector(`.${prefix}-region`).textContent = regionLabel(item.region);
    created.textContent = item.created ? date.format(item.created) : "Unknown date";
    if (item.created) created.dateTime = item.created.toISOString();
    else created.classList.add("unknown");
    iconFor(element.querySelector(".service-icon"), item.icon);
    if (row) {
      control.setAttribute("aria-label", `Select ${item.name}`);
      control.addEventListener("change", () => toggleSelection(item));
      element.addEventListener("click", (event) => {
        if (!event.target.closest("button, input, label") && !window.getSelection()?.toString()) {
          toggleSelection(item);
        }
      });
    } else {
      control.addEventListener("click", () => toggleSelection(item));
    }
    info.setAttribute("aria-label", `Info for ${item.name}`);
    info.addEventListener("click", () => openResource(item));
    return { item, element, control, badge, row };
  }

  function toggleSelection(item) {
    if (deleteBusy || !canDelete(item, liveScan)) return;
    if (selection.has(item)) selection.delete(item);
    else selection.add(item);
    updateSelectionControls();
  }

  function selectPage(checked) {
    if (deleteBusy || permissionBusy || !canUseScan(liveScan)) return;
    for (const { item } of visibleResources) {
      if (!deletionAvailable(item)) continue;
      if (checked) selection.add(item);
      else selection.delete(item);
    }
    updateSelectionControls();
  }

  function showDetails(title, ...body) {
    ui["detail-title"].textContent = title;
    ui["detail-content"].replaceChildren(...body);
    if (!ui.details.open) ui.details.showModal();
  }

  function detailList(fields) {
    const details = document.createElement("dl");
    details.className = "detail-list";
    for (const [label, value] of fields) {
      if (!value) continue;
      const term = document.createElement("dt");
      const description = document.createElement("dd");
      term.textContent = label;
      description.textContent = value;
      details.append(term, description);
    }
    return details;
  }

  function openResource(item) {
    detailItem = item;
    const scan = liveScan;
    const details = detailList([
      ["Resource type", item.type],
      ["Region", regionLabel(item.region)],
      ["Created (UTC)", item.created ? item.created.toISOString() : "Unknown"],
      ["Resource ID", item.id],
      ["ARN", item.arn],
      ["Sources", item.sources.join(", ")],
      ["Delete availability", deletionAvailabilityLabel(item, canUseScan(scan))],
    ]);
    if (item.deletionResult === null && !canDelete(item, scan)) {
      showDetails(item.name, details);
      return;
    }

    const actions = ui["resource-actions"].content.firstElementChild.cloneNode(true);
    const deleteButton = actions.querySelector(".resource-delete");
    const rescan = actions.querySelector(".resource-rescan");
    const result = actions.querySelector(".deletion-result");
    const status = actions.querySelector(".deletion-status");
    const message = actions.querySelector(".deletion-message");
    function showResult() {
      deleteButton.hidden = true;
      result.hidden = false;
      rescan.disabled = permissionBusy;
      status.textContent = deletionLabels.get(item.deletionResult.status);
      message.textContent = item.deletionResult.message;
      message.hidden = !item.deletionResult.message;
    }
    if (item.deletionResult !== null) showResult();
    deleteButton.addEventListener("click", () => confirmDeletion([item], scan, () => {
      showResult();
      rescan.focus();
    }));
    rescan.addEventListener("click", () => {
      ui.details.close();
      if (selectedProfile() === scan.profile) {
        scanResources();
      } else {
        setScanStatus(`Choose ${profileLabel(scan.profile)} to rescan this inventory.`);
        ui["aws-profile"].focus();
      }
    });
    showDetails(item.name, details, actions);
  }

  function openCoverage() {
    detailItem = null;
    const issues = Array.isArray(report.issues) ? report.issues.filter((issue) => issue && typeof issue === "object") : [];
    if (!issues.length) {
      const message = document.createElement("p");
      message.textContent = report.partial ? "This partial inventory has no issue details." :
        "No issues were reported by the selected collectors.";
      showDetails("Scan coverage", message);
      return;
    }
    const list = document.createElement("ul");
    list.className = "issues";
    for (const issue of issues) {
      const item = document.createElement("li");
      const code = document.createElement("strong");
      const scope = document.createElement("p");
      const message = document.createElement("p");
      code.textContent = issue.code || "Scan issue";
      scope.className = "issue-meta";
      scope.textContent = [issue.source, issue.region, issue.operation].filter(Boolean).join(" · ");
      message.textContent = issue.message || "";
      item.append(code, scope, message);
      list.append(item);
    }
    showDetails("Coverage issues", list);
  }

  async function inventoryRequest(path, body) {
    const headers = { "X-AWS-Inventory-Token": localToken.content };
    const request = { headers };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      request.method = "POST";
      request.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, request);
    } catch {
      throw new Error("Could not reach the local AWS Inventory server.");
    }
    let payload;
    try {
      payload = await response.json();
    } catch {
      throw new Error("The local AWS Inventory server returned an unreadable response.");
    }
    if (!response.ok) {
      const error = new Error(payload?.error || "The local AWS Inventory server could not complete the request.");
      error.status = response.status;
      error.requiresScan = payload?.requires_scan === true;
      error.ssoProfile = typeof payload?.sso_profile === "string" ? payload.sso_profile : "";
      error.diagnostic = typeof payload?.diagnostic === "string" ? payload.diagnostic : "";
      throw error;
    }
    return payload;
  }

  function profileLabel(profile) {
    return profile ?? "Default credential chain";
  }

  function selectedProfile() {
    const option = ui["aws-profile"].selectedOptions[0];
    if (!option || option.disabled) return undefined;
    return option.value || null;
  }

  function setScanStatus(message, state = "") {
    ui["scan-status"].textContent = message;
    ui["scan-status"].dataset.state = state;
  }

  function clearScanError() {
    ssoRecovery = null;
    ui["scan-error"].hidden = true;
    ui["sso-recovery"].hidden = true;
  }

  function showScanError(error, recovery = null) {
    ssoRecovery = recovery;
    ui["scan-error-message"].textContent = error.message;
    ui["scan-diagnostic"].textContent = error.diagnostic || "";
    ui["scan-diagnostic"].hidden = !error.diagnostic;
    ui["sso-recovery"].hidden = !recovery;
    ui["sso-login-note"].textContent = recovery ? `Opens AWS sign-in for ${recovery.loginProfile}.` : "";
    ui["scan-error"].hidden = false;
  }

  function dashboardBusy() {
    return scanBusy || deleteBusy || permissionBusy || ssoBusy;
  }

  function updateScanControls() {
    const profile = selectedProfile();
    const rescan = liveScan && liveScan.profile === profile;
    const busy = dashboardBusy();
    ui["aws-profile"].disabled = busy || !profilesReady;
    ui.scan.disabled = busy || !profilesReady || profile === undefined;
    ui["scan-label"].textContent = scanBusy ? "Scanning…" : rescan ? "Rescan" : "Scan";
    ui["open-file"].disabled = busy;
    ui["rescan-delete-results"].disabled = busy || !profilesReady || !rescan;
    ui["scan-controls"].setAttribute("aria-busy", String(scanBusy || permissionBusy || ssoBusy));
    ui["sso-login"].disabled = busy;
    const check = ui["check-delete-permissions"];
    const active = canUseScan(liveScan);
    check.hidden = !active || !resources.some(hasDeleteAction);
    check.disabled = busy;
    check.textContent = permissionBusy ? "Checking delete permissions…" : "Check delete permissions";
    ui["permission-status"].hidden = !rescan || scanBusy || !ui["permission-status"].textContent;
    updateDeletionMetric();
    updateSelectionControls();
  }

  async function loadProfiles() {
    setScanStatus("Loading AWS profiles…");
    clearScanError();
    ui["reload-profiles"].hidden = true;
    try {
      const data = await inventoryRequest("/api/profiles");
      if (!Array.isArray(data?.profiles) || !data.profiles.every((name) => typeof name === "string" && name)) {
        throw new Error("The server did not return a list of AWS profiles.");
      }
      const select = ui["aws-profile"];
      for (const name of [...new Set(data.profiles)].sort(compare)) {
        select.add(new Option(name, name, false, name === data.preferred_profile));
      }
      profilesReady = true;
    } catch (error) {
      showScanError(error);
      ui["reload-profiles"].hidden = false;
    } finally {
      setScanStatus("");
      updateScanControls();
    }
  }

  async function scanResources() {
    const profile = selectedProfile();
    if (dashboardBusy() || !profilesReady || profile === undefined) return;
    importVersion += 1;
    scanBusy = true;
    scanValid = false;
    selection.clear();
    ui["permission-status"].textContent = "";
    ui["import-error"].hidden = true;
    clearScanError();
    setScanStatus(`Scanning with ${profileLabel(profile)}…`);
    updateScanControls();
    try {
      const inventory = await inventoryRequest("/api/scan", { profile });
      if (typeof inventory?.scan_id !== "string" || !inventory.scan_id || inventory.profile !== profile) {
        throw new Error("The server did not return a scan for the selected AWS profile.");
      }
      useReport(inventory, { id: inventory.scan_id, profile: inventory.profile, account: inventory.account_id });
      setScanStatus("Scan finished", "success");
      ui.heading.focus();
    } catch (error) {
      setScanStatus(report ? "The previous inventory is available to browse." : "");
      const recovery = error.ssoProfile ? { profile, loginProfile: error.ssoProfile } : null;
      showScanError(error, recovery);
    } finally {
      scanBusy = false;
      updateScanControls();
      if (ui.sort.value === "delete") render();
    }
  }

  async function signInForScan() {
    const recovery = ssoRecovery;
    if (!recovery || dashboardBusy() || selectedProfile() !== recovery.profile) return;

    importVersion += 1;
    ssoBusy = true;
    setScanStatus("Waiting for AWS SSO…");
    ui["sso-login-note"].textContent = `Complete AWS sign-in for ${recovery.loginProfile} in your browser. The scan will retry automatically.`;
    updateScanControls();
    try {
      await inventoryRequest("/api/sso-login", { profile: recovery.profile });
    } catch (error) {
      setScanStatus(report ? "The previous inventory is available to browse." : "");
      showScanError(error, error.requiresScan ? null : recovery);
      return;
    } finally {
      ssoBusy = false;
      updateScanControls();
    }
    await scanResources();
  }

  async function checkDeletePermissions() {
    const scan = liveScan;
    if (permissionBusy || deleteBusy || ui["delete-dialog"].open || !canUseScan(scan)) return;
    const items = new Map(resources.filter(hasDeleteAction).map((item) => [item.deletion.id, item]));
    if (!items.size) return;

    importVersion += 1;
    permissionBusy = true;
    ui["permission-status"].textContent = "Checking delete permissions with IAM policy simulation…";
    updateScanControls();
    try {
      const response = await inventoryRequest("/api/delete-permissions", { scan_id: scan.id });
      if (!canUseScan(scan)) return;
      const statuses = new Map();
      const invalid = "The local AWS Inventory server returned invalid permission results.";
      if (!Array.isArray(response?.results)) throw new Error(invalid);
      for (const result of response.results) {
        const id = result?.resource_id;
        if (!items.has(id) || statuses.has(id) || !permissionLabels.has(result.status)) throw new Error(invalid);
        statuses.set(id, result.status);
      }

      const counts = { allowed: 0, denied: 0, unknown: 0 };
      for (const [id, item] of items) {
        item.permission = statuses.get(id) ?? "unknown";
        counts[item.permission] += 1;
        if (item.permission === "denied") selection.delete(item);
      }
      const results = `${number.format(counts.allowed)} allowed, ${number.format(counts.denied)} denied, ${number.format(counts.unknown)} unverified.`;
      const note = typeof response.message === "string" && response.message ? ` ${response.message}` : "";
      ui["permission-status"].textContent = `IAM policy simulation found ${results}${note} AWS makes the final decision when you delete.`;
    } catch (error) {
      if (error.requiresScan) {
        scanValid = false;
        selection.clear();
      }
      ui["permission-status"].textContent = error.message;
    } finally {
      permissionBusy = false;
      updateScanControls();
      if (ui.sort.value === "delete") render();
      if (ui.details.open && detailItem !== null) openResource(detailItem);
    }
  }

  function canUseScan(scan) {
    return Boolean(localToken && scan && scan === liveScan && scanValid && !scanBusy && !ssoBusy &&
      selectedProfile() === scan.profile);
  }

  function updateDeletionMetric() {
    const count = ui["not-deletable-count"];
    const note = ui["not-deletable-note"];
    if (!canUseScan(liveScan)) {
      count.textContent = "—";
      note.textContent = scanBusy ? "Scanning…" :
        liveScan ? "Scan with the selected profile" : "Live scan required";
      return;
    }

    let unsupported = 0;
    let denied = 0;
    let unchecked = 0;
    let unverified = 0;
    for (const item of resources) {
      if (item.deletion === null) unsupported += 1;
      else if (item.deletionResult !== null) continue;
      else if (item.permission === "denied") denied += 1;
      else if (item.permission === null) unchecked += 1;
      else if (item.permission === "unknown") unverified += 1;
    }
    const unsupportedLabel = `${number.format(unsupported)} unsupported`;
    if (unchecked) {
      count.textContent = "—";
      note.textContent = `${unsupportedLabel} · ${permissionBusy ? "Checking permissions…" : "Check delete permissions"}`;
    } else {
      count.textContent = number.format(denied + unsupported);
      const breakdown = [`${number.format(denied)} policy denied`, unsupportedLabel];
      if (unverified) breakdown.push(`${number.format(unverified)} unverified`);
      note.textContent = breakdown.join(" · ");
    }
  }

  function hasDeleteAction(item) {
    return item.deletion !== null && item.deletionResult === null;
  }

  function deletionAvailable(item) {
    return hasDeleteAction(item) && item.permission !== "denied";
  }

  function deletionAvailabilityLabel(item, active) {
    if (item.deletionResult !== null) return deletionLabels.get(item.deletionResult.status);
    if (!liveScan) return "Read-only report";
    if (!active) return "Scan with the selected profile";
    if (!hasDeleteAction(item)) return "No supported delete action";
    return permissionLabels.get(item.permission) ?? "Permission unchecked";
  }

  function canDelete(item, scan) {
    return !permissionBusy && canUseScan(scan) && deletionAvailable(item);
  }

  function updateSelectionControls() {
    const active = canUseScan(liveScan);
    const busy = deleteBusy || permissionBusy;
    let pageSelectable = 0;
    let pageSelected = 0;
    for (const { item, element, control, badge, row } of visibleResources) {
      const selectable = active && deletionAvailable(item);
      const selected = selectable && selection.has(item);
      control.disabled = !selectable || busy;
      if (row) {
        control.checked = selected;
        element.dataset.selected = String(selected);
        element.dataset.selectable = String(selectable && !busy);
      } else if (selectable) {
        control.setAttribute("aria-pressed", String(selected));
      } else {
        control.removeAttribute("aria-pressed");
      }
      badge.hidden = item.deletionResult === null && (!active || (row && item.permission === null));
      badge.textContent = deletionAvailabilityLabel(item, active);
      badge.dataset.state = item.deletionResult !== null ? "result" : item.permission ?? "";
      if (selectable) pageSelectable += 1;
      if (selected) pageSelected += 1;
    }
    const all = ui["select-page-all"];
    all.disabled = busy || pageSelectable === 0;
    all.checked = pageSelectable > 0 && pageSelected === pageSelectable;
    all.indeterminate = pageSelected > 0 && pageSelected < pageSelectable;
    ui.selection.hidden = !active || !resources.some(deletionAvailable);
    ui["selected-total"].textContent = number.format(selection.size);
    ui["select-page"].disabled = busy || pageSelected === pageSelectable;
    ui["clear-selection"].disabled = busy || selection.size === 0;
    ui["delete-selection"].disabled = busy || selection.size === 0;
  }

  function updateDeleteControls() {
    if (!pendingDeletion) return;
    const input = ui["delete-confirmation"];
    const { items, scan, confirmation } = pendingDeletion;
    const available = items.every((item) => canDelete(item, scan));
    const matches = input.value === confirmation;
    input.disabled = deleteBusy || !available;
    ui["delete-close"].disabled = deleteBusy;
    ui["delete-submit"].disabled = deleteBusy || !available || !matches;
    ui["delete-submit"].textContent = deleteBusy ? "Sending request…" : items.length === 1 ?
      "Delete resource" : `Delete ${number.format(items.length)} resources`;
    const message = deleteBusy ? "Sending deletion requests to AWS…" : !available ? "" :
      matches ? "Confirmation matches." : input.value ? "Enter the confirmation exactly as shown." : "";
    if (ui["delete-validation"].textContent !== message) ui["delete-validation"].textContent = message;
  }

  function deletionTarget(item) {
    return [
      ["Resource ID", item.id],
      ["Resource type", item.type],
      ["ARN", item.arn || "Unavailable"],
      ["Region", regionLabel(item.region)],
      ["Effect", item.deletion.effect],
    ];
  }

  function confirmDeletion(items, scan, onAccepted = null) {
    if (deleteBusy || ui["delete-dialog"].open || !items.length || !items.every((item) => canDelete(item, scan))) {
      return false;
    }
    const batch = items.length > 1;
    const confirmation = batch ? `DELETE ${items.length}` : items[0].deletion.confirmation;
    pendingDeletion = { items, scan, onAccepted, confirmation };
    const scope = [["AWS account", scan.account], ["AWS profile", profileLabel(scan.profile)]];
    const target = ui["delete-target"];
    if (batch) {
      const list = document.createElement("ul");
      list.className = "deletion-list";
      list.tabIndex = 0;
      list.setAttribute("aria-label", "Resources to delete");
      for (const item of items) {
        const row = document.createElement("li");
        row.append(detailList(deletionTarget(item)));
        list.append(row);
      }
      target.replaceChildren(detailList(scope), list);
    } else {
      target.replaceChildren(detailList([...scope, ...deletionTarget(items[0])]));
    }
    ui["delete-title"].textContent = batch ? `Delete ${number.format(items.length)} AWS resources` : "Delete AWS resource";
    ui["delete-identifier"].textContent = confirmation;
    ui["delete-confirmation-label"].textContent = batch ? "Confirmation phrase" : "Confirmation identifier";
    ui["delete-confirmation"].value = "";
    ui["delete-error"].hidden = true;
    updateDeleteControls();
    ui["delete-dialog"].showModal();
    ui["delete-confirmation"].focus();
    return true;
  }

  function closeDeletion() {
    if (deleteBusy) return;
    pendingDeletion = null;
    ui["delete-dialog"].close();
  }

  async function requestDeletions(items, scan, confirmation) {
    if (items.length === 1) {
      const [item] = items;
      const result = await inventoryRequest("/api/delete", {
        scan_id: scan.id,
        resource_id: item.deletion.id,
        confirmation,
      });
      const message = typeof result?.message === "string" ? result.message : "";
      return { outcomes: [{ item, status: "requested", message }], requiresScan: false };
    }

    const result = await inventoryRequest("/api/delete-batch", {
      scan_id: scan.id,
      resource_ids: items.map((item) => item.deletion.id),
      confirmation,
    });
    const error = "The local AWS Inventory server returned incomplete deletion results. Rescan to check the resources.";
    if (!Array.isArray(result?.results) || result.results.length !== items.length || typeof result.requires_scan !== "boolean") {
      throw new Error(error);
    }
    const byId = new Map(result.results.map((outcome) => [outcome?.resource_id, outcome]));
    const outcomes = items.map((item) => {
      const outcome = byId.get(item.deletion.id);
      if (!deletionLabels.has(outcome?.status) || typeof outcome.message !== "string") throw new Error(error);
      return { item, status: outcome.status, message: outcome.message };
    });
    return { outcomes, requiresScan: result.requires_scan };
  }

  function showDeletionResults(outcomes, requiresScan) {
    const counts = new Map();
    const rows = outcomes.map(({ item, status, message }) => {
      counts.set(status, (counts.get(status) ?? 0) + 1);
      const row = document.createElement("li");
      const line = document.createElement("div");
      line.className = "delete-result-line";
      const resource = document.createElement("strong");
      resource.textContent = `${item.id} · ${regionLabel(item.region)}`;
      const label = document.createElement("span");
      label.className = "badge";
      label.textContent = deletionLabels.get(status);
      line.append(resource, label);
      row.append(line);
      if (message) {
        const description = document.createElement("p");
        description.className = "delete-result-message";
        description.textContent = message;
        row.append(description);
      }
      return row;
    });
    const summary = Array.from(deletionLabels)
      .filter(([status]) => counts.has(status))
      .map(([status, label]) => `${number.format(counts.get(status))} ${label.toLowerCase()}`);
    ui["delete-results-list"].replaceChildren(...rows);
    ui["delete-results"].hidden = false;
    ui["delete-results-summary"].textContent = `${summary.join(", ")}.${requiresScan ? " Rescan to continue." : ""}`;
    ui["delete-results-title"].focus();
  }

  async function submitDeletion(event) {
    event.preventDefault();
    if (deleteBusy || !pendingDeletion || !ui["delete-dialog"].open) return;
    const { items, scan, onAccepted, confirmation } = pendingDeletion;
    if (ui["delete-confirmation"].value !== confirmation || !items.every((item) => canDelete(item, scan))) return;
    deleteBusy = true;
    ui["delete-error"].hidden = true;
    updateDeleteControls();
    updateScanControls();
    let result;
    try {
      result = await requestDeletions(items, scan, confirmation);
      for (const { item, status, message } of result.outcomes) {
        if (status === "requested" || status === "unverified") item.deletionResult = { status, message };
        selection.delete(item);
      }
      if (result.requiresScan) {
        scanValid = false;
        selection.clear();
      }
    } catch (error) {
      if (items.length > 1 && error.status === 409) {
        scanValid = false;
        selection.clear();
      }
      ui["delete-error"].textContent = error.message;
      ui["delete-error"].hidden = false;
    } finally {
      deleteBusy = false;
      updateDeleteControls();
      updateScanControls();
      if (ui.sort.value === "delete") render();
    }
    if (result) {
      closeDeletion();
      if (onAccepted) onAccepted();
      else showDeletionResults(result.outcomes, result.requiresScan);
    } else if (scanValid) {
      ui["delete-confirmation"].focus();
    } else {
      ui["delete-close"].focus();
    }
  }

  function deleteShortcut(event) {
    if (event.key !== "Delete" || event.repeat || event.defaultPrevented || event.isComposing ||
        event.ctrlKey || event.metaKey || event.altKey || event.shiftKey ||
        ui.details.open || ui["delete-dialog"].open || ui["settings-dialog"].open) return;
    const target = event.target;
    if (target instanceof Element && (target.isContentEditable ||
        target.closest('input:not([type="checkbox"]), textarea, select, [role="textbox"]'))) return;
    const focused = visibleResources.find(({ control }) => control === target);
    const items = selection.size ? [...selection] : focused ? [focused.item] : [];
    if (confirmDeletion(items, liveScan)) event.preventDefault();
  }

  ui.filters.addEventListener("submit", (event) => event.preventDefault());
  ui.filters.addEventListener("input", () => {
    currentPage = 0;
    render();
  });
  ui.filters.addEventListener("reset", () => {
    for (const kind of ["region", "type"]) {
      facets[kind].selected.clear();
      ui[`${kind}-search`].value = "";
      updateFacet(kind);
    }
    sortDirections.clear();
    toggleDates(false);
    currentPage = 0;
    requestAnimationFrame(render);
  });
  for (const kind of ["region", "type"]) {
    enableFacetResize(ui[`${kind}-options`], ui[`${kind}-resize`]);
    ui[`${kind}-search`].addEventListener("input", () => updateFacet(kind));
    ui[`${kind}-clear`].addEventListener("click", () => {
      facets[kind].selected.clear();
      updateFacet(kind);
      currentPage = 0;
      render();
    });
  }
  ui["sort-ascending"].addEventListener("click", () => setSortDirection("asc"));
  ui["sort-descending"].addEventListener("click", () => setSortDirection("desc"));
  ui["dates-toggle"].addEventListener("click", () => toggleDates(ui["date-filters"].hidden));
  ui["view-table"].addEventListener("click", () => setView("table"));
  ui["view-grid"].addEventListener("click", () => setView("grid"));
  ui["settings-open"].addEventListener("click", () => {
    ui["page-size"].value = pageSize;
    ui["settings-dialog"].showModal();
    ui["page-size"].focus();
  });
  ui["settings-close"].addEventListener("click", () => ui["settings-dialog"].close());
  ui["settings-form"].addEventListener("submit", applyPageSize);
  ui.previous.addEventListener("click", () => {
    currentPage -= 1;
    render();
  });
  ui.next.addEventListener("click", () => {
    currentPage += 1;
    render();
  });
  ui.issues.addEventListener("click", openCoverage);
  ui["open-file"].addEventListener("click", () => ui.file.click());
  ui.file.addEventListener("change", async () => {
    const file = ui.file.files[0];
    ui.file.value = "";
    if (!file || dashboardBusy()) return;
    const version = ++importVersion;
    try {
      const parsed = JSON.parse((await file.text()).replace(/^\uFEFF/, ""));
      if (version !== importVersion || dashboardBusy()) return;
      useReport(parsed);
      ui["import-error"].hidden = true;
      if (localToken) {
        clearScanError();
        if (ui["delete-dialog"].open) closeDeletion();
        if (ui.details.open) ui.details.close();
        setScanStatus("Viewing an imported JSON report.");
        updateScanControls();
      }
    } catch (error) {
      if (version !== importVersion) return;
      ui["import-error"].textContent = error instanceof SyntaxError ?
        "This file could not be read as JSON." : error.message;
      ui["import-error"].hidden = false;
    }
  });

  const embedded = JSON.parse(byId("inventory-data").textContent);
  if (embedded) useReport(embedded);
  else {
    ui.welcome.hidden = false;
    if (localToken) ui["welcome-message"].textContent = "Choose an AWS profile and select Scan to load your inventory.";
  }

  if (localToken) {
    ui["local-scan"].hidden = false;
    ui["aws-profile"].addEventListener("change", () => {
      selection.clear();
      clearScanError();
      if (liveScan && selectedProfile() !== liveScan.profile) {
        setScanStatus("Scan with the selected profile to refresh the inventory.");
      } else if (canUseScan(liveScan)) {
        setScanStatus("Scan finished", "success");
      } else {
        setScanStatus("");
      }
      updateScanControls();
      if (ui.sort.value === "delete") render();
    });
    ui.scan.addEventListener("click", scanResources);
    ui["sso-login"].addEventListener("click", signInForScan);
    ui["check-delete-permissions"].addEventListener("click", checkDeletePermissions);
    ui["reload-profiles"].addEventListener("click", loadProfiles);
    ui["select-page"].addEventListener("click", () => selectPage(true));
    ui["select-page-all"].addEventListener("change", () => selectPage(ui["select-page-all"].checked));
    ui["clear-selection"].addEventListener("click", () => {
      selection.clear();
      updateSelectionControls();
    });
    ui["delete-selection"].addEventListener("click", () => confirmDeletion([...selection], liveScan));
    ui["dismiss-delete-results"].addEventListener("click", () => {
      ui["delete-results"].hidden = true;
      ui["results-heading"].focus();
    });
    ui["rescan-delete-results"].addEventListener("click", scanResources);
    ui["delete-close"].addEventListener("click", closeDeletion);
    ui["delete-dialog"].addEventListener("cancel", (event) => {
      event.preventDefault();
      closeDeletion();
    });
    ui["delete-confirmation"].addEventListener("input", updateDeleteControls);
    ui["delete-form"].addEventListener("submit", submitDeletion);
    document.addEventListener("keydown", deleteShortcut);
    loadProfiles();
  }
})();
