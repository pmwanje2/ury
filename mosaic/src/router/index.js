import { createRouter, createWebHistory } from "vue-router";
import { centralLoginPolicy } from "../../../packages/core/src/login-policy";
import { loginReturnTarget } from "../../../packages/core/src/login-return";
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

router.beforeEach(to => {
  const boot = window.frappe?.boot;
  const login = to.name === 'Login';
  const target = loginReturnTarget('/mosaic', login ? to.query.redirect : '/mosaic' + to.fullPath);
  if (boot?.authenticated === true) {
    if (login) return target.slice('/mosaic'.length) || '/';
    return;
  }
  if (centralLoginPolicy(boot) !== false) {
    window.location.replace('/login?redirect-to=' + encodeURIComponent(target));
    return false;
  }
  if (!login) return { name: 'Login', query: { redirect: target }, replace: true };
});

export default router;
