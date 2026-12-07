import { createRouter, createWebHistory } from 'vue-router'
import DashboardView from './views/DashboardView.vue'
import LibraryView from './views/LibraryView.vue'
import ReviewWorkbenchView from './views/ReviewWorkbenchView.vue'
import RulesView from './views/RulesView.vue'
import SettingsView from './views/SettingsView.vue'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'dashboard', component: DashboardView },
    { path: '/review', name: 'review', component: ReviewWorkbenchView },
    { path: '/library', name: 'library', component: LibraryView },
    { path: '/rules', name: 'rules', component: RulesView },
    { path: '/settings', name: 'settings', component: SettingsView },
  ],
})
