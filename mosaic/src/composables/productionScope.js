import { parseFrappeError } from "../../../packages/core/src/frappe/errors";
import { t } from "../i18n";
import { reactive, watch } from "vue";
import { FrappeApp } from "frappe-js-sdk";

export const productionScopeKey = Symbol("productionScope");

export function createProductionScope() {
  const call = new FrappeApp(window.location.origin).call();
  const companyKey = "ury_active_company_id";
  const branchKey = "ury_active_branch_id";
  const scope = reactive({
    company: readTabScoped(companyKey),
    branch: readTabScoped(branchKey),
    companies: [],
    branches: [],
    ready: false,
    loading: true,
    error: "",
  });
  let assignedBranches = [];

  function selectBranches() {
    scope.branches = scope.company === "all" ? assignedBranches
      : assignedBranches.filter(branch => branch.company === scope.company);
    scope.branch = resolveSelection(scope.branches, scope.branch);
    writeTabScoped(companyKey, scope.company);
    writeTabScoped(branchKey, scope.branch);
  }

  async function initialize() {
    try {
      const { message } = await call.get("ury.ury.api.ury_kot_display.get_production_scope");
      scope.companies = message.companies;
      assignedBranches = message.branches;
      scope.company = resolveSelection(scope.companies, scope.company);
      selectBranches();
      scope.ready = assignedBranches.length > 0;
      if (!scope.ready) scope.error = t("You are not assigned to a kitchen branch — ask a manager");
      watch(() => scope.company, selectBranches, { flush: "sync" });
      watch(() => scope.branch, branch => writeTabScoped(branchKey, branch));
    } catch (error) {
      scope.error = parseFrappeError(error, t("Unable to load branches. Please reload to retry."));
    } finally {
      scope.loading = false;
    }
  }

  return { scope, initialize };
}

function resolveSelection(records, selected) {
  if (records.some((record) => record.name === selected)) return selected;
  if (selected === "all" && records.length > 1) return "all";
  return records[0]?.name || "all";
}

// Match the dashboard's per-tab selection and shared default for new tabs.
function readTabScoped(key) {
  for (const storage of ["sessionStorage", "localStorage"]) {
    try {
      const value = window[storage].getItem(key);
      if (value) return value;
    } catch {
      // Storage can be unavailable in private browsing.
    }
  }
  return "";
}

function writeTabScoped(key, value) {
  for (const storage of ["sessionStorage", "localStorage"]) {
    try {
      window[storage].setItem(key, value);
    } catch {
      // Keep the selection in memory when storage is unavailable.
    }
  }
}
