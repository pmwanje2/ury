import './index.css';
import { createApp } from "vue";
import App from "./App.vue";

import router from './router';
import { createPinia } from 'pinia'
import NotificationModal from './components/NotificationModal.vue';



const pinia = createPinia()
const app = createApp(App);

app.use(pinia);
app.use(router);
app.component('NotificationModal', NotificationModal);
router.isReady().then(() => app.mount("#app"));
