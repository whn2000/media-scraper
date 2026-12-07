import { createPinia } from 'pinia'
import { createApp } from 'vue'
import App from './App.vue'
import { router } from './router'
import './style.css'

const savedTheme =
  typeof localStorage !== 'undefined' ? localStorage.getItem('ms-theme') : null
if (savedTheme === 'light' || savedTheme === 'dark') {
  document.documentElement.setAttribute('data-theme', savedTheme)
}

createApp(App).use(createPinia()).use(router).mount('#app')
