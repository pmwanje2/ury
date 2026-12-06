import { createRouter, createWebHistory } from "vue-router";
import { centralLoginPolicy } from "../../../packages/core/src/login-policy";
import authRoutes from "./auth";
import ProductionDashboard from "../components/production/ProductionDashboard.vue";
import KOT from "../components/kot.vue";

const routes = [
  {
    path: "/",
    name: "Home",
    component: ProductionDashboard,
  },

  {
    path: "/:production",
    name: "KOT",
    component: KOT,
    props: true,
  },

  ...authRoutes,
];

const router = createRouter({
  history: createWebHistory("/mosaic/"),
  routes,
});

router.beforeEach(() => {
  const boot = window.frappe?.boot;
  if (centralLoginPolicy(boot) !== false && boot?.authenticated !== true) {
    window.location.replace("/login?redirect-to=%2Fmosaic");
    return false;
  }
});

export default router;
