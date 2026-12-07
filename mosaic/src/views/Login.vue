<template>
  <div v-if="centralLogin" class="min-h-screen flex flex-col items-center justify-center">
    <button type="button" class="bg-[var(--ac)] text-white p-2 rounded-[7px]"
      :disabled="signingIn" @click="centralSignIn">Sign in with MAX\MUS</button>
    <p v-if="error" role="alert">{{ error }}</p>
  </div>
  <div v-else class="min-h-screen bg-[var(--bg)] flex">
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
import { loginReturnTarget } from "../../../packages/core/src/login-return";
import { centralLoginPolicy } from "../../../packages/core/src/login-policy";
export default {
  computed: {
    returnTarget() {
      return loginReturnTarget("/mosaic", this.$route.query.redirect);
    },
    centralLogin() {
      return centralLoginPolicy(window.frappe?.boot) !== false;
    },
  },
  data() {
	return {
	  signingIn: false,
	  error: "",
	  email: null,
	  password: null,
	};
  },
  inject: ["$auth"],
  methods: {
    async centralSignIn() {
      if (this.signingIn) return;
      this.signingIn = true;
      this.error = "";
      try {
        const response = await fetch("/api/method/ury.www.mosaic.start_central_sso", {
          method: "POST",
          headers: { "X-Frappe-CSRF-Token": window.csrf_token },
          body: new URLSearchParams({ redirect_to: this.returnTarget }),
        });
        if (!response.ok) throw new Error();
        const { message } = await response.json();
        if (!message?.auth_url) throw new Error();
        window.location.assign(message.auth_url);
      } catch {
        this.error = this.__("Unable to start sign-in. Please try again.");
        this.signingIn = false;
      }
    },
	async login() {
	  if (this.email && this.password) {
		let res = await this.$auth.login(this.email, this.password);
		if (res?.message === "Logged In" || res?.message === "No App") {
		  window.location.replace(this.returnTarget);
		}
	  }
	},
  },
};
</script>
