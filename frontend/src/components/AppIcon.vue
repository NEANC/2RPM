<script setup lang="ts">
const paths = {
  home: 'M3 10 12 3l9 7v10h-6v-7H9v7H3Z',
  monitor: 'M3 4h18v13H3z M9 21h6 M12 17v4 M6 11h3l2-4 2 7 2-4h3',
  screenshot: 'M8 6l2-3h4l2 3h5v14H3V6Z M16 13a4 4 0 1 1-8 0 4 4 0 1 1 8 0',
  push: 'M5 10a7 7 0 0 1 14 0v4l2 3H3l2-3Z M10 20q2 2 4 0',
  external: 'M11 5H4v15h15v-7 M10 14 21 3 M14 3h7v7',
  logs: 'M5 3h10l4 4v14H5Z M14 3v5h5 M9 12h6 M9 16h6',
  settings: 'M4 7h5m4 0h7M4 17h9m4 0h3 M13 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0 M17 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  pulse: 'M2 12h5l3-8 4 16 3-8h5',
  folder: 'M3 19V5h7l2 3h9v11Z',
  add: 'M5 12h14 M12 5v14',
  save: 'M4 3h13l3 3v15H4Z M8 3v6h8V3 M8 21v-8h8v8',
  play: 'M6 4 20 12 6 20Z',
  check: 'M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0 M8.5 12l2.5 2.5 5-5',
  arrow: 'm9 6 6 6-6 6',
} as const
defineProps<{ name: keyof typeof paths }>()
</script>

<template>
  <svg class="app-icon" viewBox="0 0 24 24" width="18" height="18"
    fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"
    stroke-linejoin="round" aria-hidden="true">
    <path :d="paths[name]" />
  </svg>
</template>
