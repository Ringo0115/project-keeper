// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { Cloud, Laptop } from 'lucide-react';
import { useT } from '../../i18n/useT';

export type CloudMode = 'local' | 'cloud';

interface CloudModeToggleProps {
  value: CloudMode;
  onChange: (mode: CloudMode) => void;
  /** False renders the cloud half dimmed; selecting it is still allowed so
   *  the dispatch card can explain what to configure. */
  configured?: boolean;
}

/** The composer's local / cloud switch (prototype: 本地 | 云端). */
export default function CloudModeToggle({
  value,
  onChange,
  configured = true,
}: CloudModeToggleProps) {
  const t = useT();
  const base =
    'inline-flex items-center gap-1 rounded-md px-2 py-1 text-caption transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40';
  return (
    <div
      role="group"
      aria-label={t('cloud.mode.aria')}
      data-testid="cloud-mode-toggle"
      className="inline-flex shrink-0 items-center rounded-lg border border-border bg-sidebar p-0.5"
    >
      <button
        type="button"
        aria-pressed={value === 'local'}
        onClick={() => onChange('local')}
        className={`${base} ${
          value === 'local'
            ? 'bg-card text-primary shadow-sm'
            : 'text-secondary hover:text-primary'
        }`}
      >
        <Laptop size={13} aria-hidden="true" />
        {t('cloud.mode.local')}
      </button>
      <button
        type="button"
        aria-pressed={value === 'cloud'}
        onClick={() => onChange('cloud')}
        title={configured ? undefined : t('cloud.settings.notConfigured')}
        className={`${base} ${
          value === 'cloud'
            ? 'bg-card text-accent shadow-sm'
            : configured
              ? 'text-secondary hover:text-primary'
              : 'text-secondary/60 hover:text-secondary'
        }`}
      >
        <Cloud size={13} aria-hidden="true" />
        {t('cloud.mode.cloud')}
        {!configured && (
          <span
            aria-hidden="true"
            className="h-1.5 w-1.5 rounded-full bg-warning"
          />
        )}
      </button>
    </div>
  );
}
