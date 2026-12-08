// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Temporary config for smoke-testing against the isolated dev daemon on
// port 8321 (the packaged keeper.app owns 8000). Not used by any npm
// script — safe to delete after the beta-badge visual pass.
import { mergeConfig } from 'vitest/config'
import base from './vite.config'

export default mergeConfig(base, {
  server: {
    proxy: {
      '/api': 'http://localhost:8321',
      '/ws': {
        target: 'ws://localhost:8321',
        ws: true,
      },
    },
  },
})
