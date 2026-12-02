<script setup lang="ts">
import { storeToRefs } from 'pinia'
import { RouterLink, RouterView } from 'vue-router'
import { useUserStore } from '../stores/user'

const { user, tenant, status } = storeToRefs(useUserStore())
</script>

<template>
  <div class="workspace">
    <aside class="sidebar" aria-label="工作台侧栏">
      <div class="brand">
        <span class="brand-mark" aria-hidden="true">旅</span>
        <div><strong>企业差旅</strong><small>智能工作台</small></div>
      </div>
      <nav aria-label="工作台导航">
        <RouterLink :to="{ name: 'dashboard' }" class="nav-link"
          >工作台概览</RouterLink
        >
      </nav>
    </aside>
    <div class="workspace-body">
      <header class="topbar">
        <span>差旅工作台</span>
        <div class="user-area">
          <span v-if="tenant">{{ tenant.displayName }}</span>
          <span class="avatar" aria-hidden="true">{{
            user?.displayName.slice(0, 1) || '访'
          }}</span>
          <span>{{
            status === 'signed-in' && user ? user.displayName : '访客'
          }}</span>
          <RouterLink :to="{ name: 'login' }" class="text-link"
            >登录入口</RouterLink
          >
        </div>
      </header>
      <main class="content">
        <RouterView />
      </main>
    </div>
  </div>
</template>
