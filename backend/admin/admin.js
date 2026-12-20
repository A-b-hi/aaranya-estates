"use strict";

const $ = (id) => document.getElementById(id);

let csrfToken = "";
let leads = [];

const statuses = [
    "new",
    "contacted",
    "qualified",
    "converted",
    "closed"
];

async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});

    if (options.body) {
        headers.set("Content-Type", "application/json");
    }

    if (csrfToken) {
        headers.set("X-CSRF-Token", csrfToken);
    }

    const response = await fetch(path, {
        ...options,
        headers,
        credentials: "same-origin",
        cache: "no-store"
    });

    const data = await response.json().catch(() => ({}));

    if (!response.ok) {
        const error = new Error(
            typeof data.detail === "string"
                ? data.detail
                : data.error || "Request failed."
        );

        error.status = response.status;
        throw error;
    }

    return data;
}

function showLogin() {
    csrfToken = "";
    leads = [];

    $("leadsTable").replaceChildren();
    $("leadDetails").replaceChildren();

    if ($("leadDialog").open) {
        $("leadDialog").close();
    }

    for (const id of [
        "totalLeads",
        "newLeads",
        "viewingLeads",
        "convertedLeads"
    ]) {
        $(id).textContent = "0";
    }

    $("dashboardMessage").textContent = "";
    $("dashboard").hidden = true;
    $("loginScreen").hidden = false;
    $("password").value = "";
}

async function showDashboard() {
    $("loginScreen").hidden = true;
    $("dashboard").hidden = false;
    await loadLeads();
}

/* Authentication */

$("loginForm").addEventListener("submit", async (event) => {
    event.preventDefault();

    const button = event.target.querySelector("button");

    button.disabled = true;
    button.textContent = "Signing in...";
    $("loginError").textContent = "";

    try {
        const data = await api("/api/admin/login", {
            method: "POST",
            body: JSON.stringify({
                username: $("username").value.trim(),
                password: $("password").value
            })
        });

        csrfToken = data.csrf_token;
        $("password").value = "";

        await showDashboard();

    } catch (error) {
        $("loginError").textContent =
            error.status === 429
                ? "Too many attempts. Please wait one minute."
                : error.message;
    } finally {
        button.disabled = false;
        button.textContent = "Sign in";
    }
});

$("logoutBtn").addEventListener("click", async () => {
    try {
        await api("/api/admin/logout", {
            method: "POST"
        });

        showLogin();

    } catch (error) {
        handleError(error);
    }
});

function handleError(error) {
    if (error.status === 401) {
        showLogin();
        $("loginError").textContent =
            "Please sign in again.";
    } else {
        $("dashboardMessage").textContent =
            error.message;
    }
}

/* Load leads */

async function loadLeads() {
    $("dashboardMessage").textContent = "Loading leads...";

    try {
        const data = await api("/api/admin/leads");

        leads = data.leads || [];

        updateStats();
        renderLeads();

    } catch (error) {
        handleError(error);
    }
}

function updateStats() {
    $("totalLeads").textContent = leads.length;

    $("newLeads").textContent = leads.filter(
        lead => lead.status === "new"
    ).length;

    $("viewingLeads").textContent = leads.filter(
        lead => lead.enquiry_type === "viewing"
    ).length;

    $("convertedLeads").textContent = leads.filter(
        lead => lead.status === "converted"
    ).length;
}

/* Search and filters */

function getFilteredLeads() {
    const search = $("searchInput").value
        .trim().toLowerCase();

    const status = $("statusFilter").value;
    const type = $("typeFilter").value;

    return leads.filter(lead => {
        const searchable = [
            lead.id,
            lead.name,
            lead.email,
            lead.phone,
            lead.property_id,
            lead.message
        ].filter(Boolean).join(" ").toLowerCase();

        return (
            (!search || searchable.includes(search)) &&
            (!status || lead.status === status) &&
            (!type || lead.enquiry_type === type)
        );
    });
}

function formatDate(value) {
    if (!value) return "—";

    const date = new Date(value);

    return Number.isNaN(date.getTime())
        ? value
        : date.toLocaleDateString("en-IN", {
            day: "numeric",
            month: "short",
            year: "numeric"
        });
}

function addCell(row, value) {
    const cell = document.createElement("td");

    cell.textContent = value || "—";
    row.appendChild(cell);

    return cell;
}

/* Render table safely */

function renderLeads() {
    const table = $("leadsTable");
    const filtered = getFilteredLeads();

    table.replaceChildren();

    $("dashboardMessage").textContent =
        `Showing ${filtered.length} of ${leads.length} leads`;

    if (!filtered.length) {
        const row = document.createElement("tr");
        const cell = addCell(row, "No matching leads found.");

        cell.colSpan = 7;
        table.appendChild(row);
        return;
    }

    for (const lead of filtered) {
        const row = document.createElement("tr");

        addCell(row, lead.name);

        const contact = addCell(row, lead.email);
        contact.appendChild(document.createElement("br"));
        contact.appendChild(
            document.createTextNode(lead.phone || "—")
        );

        addCell(row, lead.enquiry_type);
        addCell(row, lead.property_id);
        addCell(row, formatDate(lead.created_at));

        const statusCell = document.createElement("td");
        const select = document.createElement("select");

        select.setAttribute(
            "aria-label",
            `Status for ${lead.name}`
        );

        for (const status of statuses) {
            const option = document.createElement("option");

            option.value = status;
            option.textContent =
                status.charAt(0).toUpperCase() + status.slice(1);

            select.appendChild(option);
        }

        select.value = statuses.includes(lead.status)
            ? lead.status
            : "new";

        select.className = `status-${select.value}`;

        select.addEventListener("change", async () => {
            const previous = lead.status;
            const next = select.value;

            select.disabled = true;

            try {
                await api(
                    `/api/admin/leads/${encodeURIComponent(lead.id)}`,
                    {
                        method: "PATCH",
                        body: JSON.stringify({ status: next })
                    }
                );

                lead.status = next;

                updateStats();
                renderLeads();

                $("dashboardMessage").textContent =
                    "Lead status updated successfully.";

            } catch (error) {
                select.value = previous;
                handleError(error);
            } finally {
                select.disabled = false;
            }
        });

        statusCell.appendChild(select);
        row.appendChild(statusCell);

        const detailsCell = document.createElement("td");
        const detailsButton = document.createElement("button");

        detailsButton.textContent = "View";

        detailsButton.addEventListener("click", () => {
            showDetails(lead);
        });

        detailsCell.appendChild(detailsButton);
        row.appendChild(detailsCell);

        table.appendChild(row);
    }
}

/* Enquiry details */

function showDetails(lead) {
    const container = $("leadDetails");

    container.replaceChildren();

    const fields = [
        ["Reference", lead.id],
        ["Name", lead.name],
        ["Email", lead.email],
        ["Phone", lead.phone],
        ["Enquiry type", lead.enquiry_type],
        ["Property", lead.property_id],
        ["Viewing date", lead.viewing_date],
        ["Message", lead.message],
        ["Status", lead.status],
        ["Received", formatDate(lead.created_at)]
    ];

    for (const [label, value] of fields) {
        const paragraph = document.createElement("p");
        const heading = document.createElement("strong");

        heading.textContent = `${label}: `;

        paragraph.appendChild(heading);
        paragraph.appendChild(
            document.createTextNode(value || "—")
        );

        container.appendChild(paragraph);
    }

    $("leadDialog").showModal();
}

$("closeDialog").addEventListener("click", () => {
    $("leadDialog").close();
});

$("searchInput").addEventListener("input", renderLeads);
$("statusFilter").addEventListener("change", renderLeads);
$("typeFilter").addEventListener("change", renderLeads);
$("refreshBtn").addEventListener("click", loadLeads);

/* Restore existing session */

async function initialise() {
    try {
        const data = await api("/api/admin/session");

        csrfToken = data.csrf_token;

        await showDashboard();

    } catch (error) {
        showLogin();

        if (error.status !== 401) {
            $("loginError").textContent =
                "Unable to connect to the server.";
        }
    }
}

initialise();