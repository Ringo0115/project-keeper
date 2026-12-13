// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import CloudModeToggle from './CloudModeToggle';

describe('CloudModeToggle', () => {
  it('switches between local and cloud', () => {
    const onChange = vi.fn();
    render(<CloudModeToggle value="local" onChange={onChange} configured />);
    const cloud = screen.getByRole('button', { name: /Cloud/ });
    expect(cloud).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(cloud);
    expect(onChange).toHaveBeenCalledWith('cloud');
  });

  it('marks an unconfigured cloud side', () => {
    render(<CloudModeToggle value="local" onChange={() => {}} configured={false} />);
    const cloud = screen.getByRole('button', { name: /Cloud/ });
    expect(cloud).toHaveAttribute(
      'title',
      'Cloud execution is not configured yet.',
    );
  });
});
