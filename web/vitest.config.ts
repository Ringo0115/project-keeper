// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'
import { projectPageAlias, projectPageDedupe } from './dev/projectPage'

export default defineConfig({
  plugins: [react()],
  resolve: { alias: projectPageAlias(), dedupe: projectPageDedupe },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./test-setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
    css: false,
  },
})
