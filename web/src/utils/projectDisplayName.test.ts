// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { describe, expect, it } from 'vitest';
import { translate } from '../i18n/useT';
import { projectDisplayName } from './projectDisplayName';

const zh = (k: Parameters<typeof translate>[1]) => translate('zh', k);
const en = (k: Parameters<typeof translate>[1]) => translate('en', k);

describe('projectDisplayName', () => {
  it('renders the scratch project through the catalog in each locale', () => {
    const scratch = { name: 'Quick Tasks', is_scratch: true };
    expect(projectDisplayName(scratch, en)).toBe('Quick workspace');
    expect(projectDisplayName(scratch, zh)).toBe('快速工作区');
  });

  it('leaves every other project name alone', () => {
    expect(projectDisplayName({ name: 'keeper-marketing', is_scratch: false }, zh)).toBe('keeper-marketing');
    expect(projectDisplayName({ name: 'keeper-marketing' }, zh)).toBe('keeper-marketing');
  });
});
