<script setup lang="ts">
import { RouterLink } from 'vue-router'
</script>

<template>
  <main class="login-shell">
    <section class="login-panel" aria-labelledby="login-title">
      <span class="brand-mark" aria-hidden="true">旅</span>
      <h1 id="login-title">企业差旅平台登录</h1>
      <p>登录服务尚未接入。你可以访问演示工作台查看页面布局。</p>
      <RouterLink :to="{ name: 'dashboard' }" class="primary-link"
        >进入演示工作台</RouterLink
      >
    </section>
  </main>
</template>
