import { createPinia } from 'pinia'
import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import './styles/global.css'

// 入口只加载路由与会话状态。页面组件和样式随路由加载。
createApp(App).use(createPinia()).use(router).mount('#app')
