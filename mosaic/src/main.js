import './index.css';
import { logout } from './logout';
import i18n, { applyDocumentLocale } from './i18n';
applyDocumentLocale();
import { createApp, reactive } from "vue";
import App from "./App.vue";

import { isNavigationFailure } from 'vue-router';
import router from './router';

const app = createApp(App);

// Plugins
app.use(router);
app.use(i18n);

// Global Properties,
// components can inject this via inject: ["$auth"]
const auth = reactive({
	async login(usr, pwd) {
		const res = await fetch("/api/method/login", {
			method: "POST",
			headers: { "Content-Type": "application/x-www-form-urlencoded" },
			body: new URLSearchParams({ usr, pwd }),
		});
		if (!res.ok) {
			return null;
		}
		return await res.json();
	},
	logout,
});
app.provide("$auth", auth);

// A guest redirected by the router must never mount the dashboard or start its requests.
router.isReady().then(() => app.mount("#app")).catch(error => {
  if (!isNavigationFailure(error)) throw error;
});
