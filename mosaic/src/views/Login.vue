<template>
  <div v-if="!centralLogin" class="min-h-screen bg-[var(--bg)] flex">
	<div class="mx-auto w-full max-w-sm lg:w-96">
	  <form @submit.prevent="login" class="space-y-6">
		<label for="email">{{ __("Username:") }}</label>
		<input type="text" v-model="email" />
		<br />
		<label for="password">{{ __("Password:") }}</label>
		<input type="password" v-model="password" />

		<button
		  class="bg-[var(--ac)] block text-white p-2 hover:opacity-90 rounded-[7px]"
		  type="submit"
		>
		  {{ __("Sign in") }}
		</button>
	  </form>
	</div>
  </div>
</template>
<script>
import { centralLoginPolicy } from "../../../packages/core/src/login-policy";
export default {
  computed: {
    centralLogin() {
      return centralLoginPolicy(window.frappe?.boot) !== false;
    },
  },
  created() {
    if (this.centralLogin) window.location.replace("/login?redirect-to=%2Fmosaic");
  },
  data() {
	return {
	  email: null,
	  password: null,
	};
  },
  inject: ["$auth"],
  async mounted() {
	if (this.$route?.query?.route) {
	  this.redirect_route = this.$route.query.route;
	  this.$router.replace({ query: null });
	}
  },
  methods: {
	async login() {
	  if (this.email && this.password) {
		let res = await this.$auth.login(this.email, this.password);
		if (res) {
		  this.$router.push({ name: "Home" });
		}
	  }
	},
  },
};
</script>
