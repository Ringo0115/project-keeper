// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { useState, useEffect, useRef, useCallback } from 'react';
import type { ProviderRegistry } from '../types';
import { useAutosave } from '../hooks/useAutosave';
import { api } from '../config';
import BetaBadge from './BetaBadge';
import SettingsSection, { SettingsGroup } from './SettingsSection';
import PageToolbar from './PageToolbar';
import AppearanceSection from './AppearanceSection';
import AutosaveStatusPill from './AutosaveStatusPill';
import CredentialCards from './CredentialCards';
import PairPhone from './PairPhone';
import SubAgentSettings from './SubAgentSettings';
import ConnectorSettings from './ConnectorSettings';
import CloudExecutionSettings from './cloud/CloudExecutionSettings';
import GlobalSkillsSettings from './GlobalSkillsSettings';
import { useScrollHairline } from '../hooks/useScrollHairline';
import SettingsRail, { scrollToSettingsSection, type SettingsRailSection } from './SettingsRail';
import { useLocale } from '../i18n/LocaleContext';
import { LOCALES } from '../i18n/locales';
import { useT } from '../i18n/useT';
import {
  setPerformanceUsage,
  usePerformanceUsage,
  type PerformanceUsageMode,
} from '../hooks/usePerformanceUsage';
import Select from './Select';

interface GlobalSettingsProps {
  onBack: () => void;
  /** First-journey tour replay, surfaced in About (see AboutSection). */
  onTakeTour?: () => void;
  canTakeTour?: boolean;
  /**
   * A `data-settings-section` id to scroll into view on open (the composer
   * pin's "API key required" row sends 'llm'). Applied once the settings have
   * loaded, so the fields above it have their final height.
   */
  scrollToSection?: string;
}

const API_BASE = import.meta.env.VITE_API_BASE || '';

/** The fields this page edits directly; every other section saves itself. */
interface GlobalSettingsPatch {
  user_preferences_content: string;
  scratch_workspace: string;
  performance_usage: PerformanceUsageMode;
}

/**
 * Index-rail entries for the global settings document (spec 011 §0.8).
 *
 * `groupKey` mirrors the `SettingsGroup` chapters in the document below, the
 * same way PROJECT_SETTINGS_SECTIONS does — the rail reads as four chapters
 * plus a trailing entry rather than twelve flat peers. The array order must
 * stay in step with DOM order: the rail renders in DOM order, and a chapter
 * whose entries were interleaved would print twice.
 *
 * Order changed with the chapter migration — About You / Quick Tasks Workspace
 * moved ABOVE the model sections so General is contiguous. They were
 * previously stranded between Fallback Models and Credentials, which is why
 * no chapter could be drawn around anything.
 */
export const GLOBAL_SETTINGS_SECTIONS: SettingsRailSection[] = [
  { id: 'language', labelKey: 'global.language', groupKey: 'settings.group.general' },
  { id: 'appearance', labelKey: 'appearance.title', groupKey: 'settings.group.general' },
  { id: 'performance-usage', labelKey: 'settings.performance.title', groupKey: 'settings.group.general' },
  { id: 'about-you', labelKey: 'global.aboutYou.label', groupKey: 'settings.group.general' },
  { id: 'quick-tasks-workspace', labelKey: 'global.scratch.label', groupKey: 'settings.group.general' },
  { id: 'llm', labelKey: 'cards.heading', groupKey: 'settings.group.model' },
  { id: 'connectors', labelKey: 'settingsRail.connectors', groupKey: 'settings.group.capabilities' },
  { id: 'skills', labelKey: 'settings.skills.label', groupKey: 'settings.group.capabilities' },
  { id: 'sub-agents', labelKey: 'global.subAgents.heading', groupKey: 'settings.group.capabilities' },
  { id: 'cloud', labelKey: 'cloud.settings.title', groupKey: 'settings.group.capabilities' },
  { id: 'phone-pairing', labelKey: 'settingsRail.phone', groupKey: 'settings.group.device' },
];

/**
 * The section an `open-global-settings` window event asks for
 * (`detail.section`), or undefined for a bare "open settings". App's listener
 * feeds it to `scrollToSection`. Anything that is not a non-empty string is
 * ignored, so an older dispatcher with no detail still just opens the page.
 */
export function requestedSettingsSection(event: Event): string | undefined {
  const detail = (event as CustomEvent<unknown>).detail;
  if (!detail || typeof detail !== 'object') return undefined;
  const section = (detail as { section?: unknown }).section;
  return typeof section === 'string' && section ? section : undefined;
}

export default function GlobalSettings({ onBack, scrollToSection }: GlobalSettingsProps) {
  const [userPreferences, setUserPreferences] = useState('');
  const [scratchWorkspace, setScratchWorkspace] = useState('');
  const [providers, setProviders] = useState<ProviderRegistry>({});
  const [loading, setLoading] = useState(true);
  const { locale, setLocale } = useLocale();
  const t = useT();
  // Live preference shared with the composer status bar.
  const performanceUsage = usePerformanceUsage();
  // Scroll container ref — the SettingsRail scopes section discovery,
  // scrollspy, and jump-scrolls to this element.
  const scrollContainerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    fetch(`${API_BASE}/api/v2/settings`)
      .then(r => r.json())
      .then(data => {
        setUserPreferences(data.user_preferences_content || '');
        // Empty means "use the default": show the effective default path
        // (the daemon reports it), never keeper's placeholder.
        setScratchWorkspace(
          data.scratch_workspace
            || (data as { scratch_workspace_default?: string }).scratch_workspace_default
            || '',
        );
        setLoading(false);
      })
      .catch(() => setLoading(false));
  }, []);

  // Deep link: same shared section-scroll as project settings' anchor.
  useEffect(() => {
    if (loading || !scrollToSection || !scrollContainerRef.current) return;
    scrollToSettingsSection(scrollContainerRef.current, scrollToSection);
  }, [loading, scrollToSection]);

  useEffect(() => {
    fetch(`${API_BASE}/api/v2/providers`)
      .then(r => r.json())
      .then(data => setProviders(data))
      .catch(() => {});
  }, []);

  // Save-as-you-go, exactly like project settings. This page used to end in
  // one Save button below thirteen sections — a user who edited About You had
  // to scroll the whole document to keep the change, past sections that had
  // all been saving themselves the entire time. PUT /settings ignores fields
  // it is not sent, so each edit travels as its own partial patch.
  const savePatch = useCallback(async (patch: Partial<GlobalSettingsPatch>) => {
    await api('/api/v2/settings', { method: 'PUT', body: JSON.stringify(patch) });
  }, []);
  const autosave = useAutosave<GlobalSettingsPatch>(savePatch);
  const hairline = useScrollHairline();
  const { saveNow, saveSoon } = autosave;

  return (
    // A sheet (design pass D): the toolbar belongs to it — no band of its
    // own, a hairline only once the body is scrolled under it.
    <div className="sheet sheet-pad-top flex flex-col flex-1 min-h-0 bg-card">
      {/* Same toolbar as project settings — the two settings surfaces are one
          design. No parent crumb: global settings belongs to no project. */}
      <PageToolbar
        title={t('global.title')}
        onBack={onBack}
        backTestId="global-settings-back-button"
        titleTestId="global-settings-title"
        scrolled={hairline.scrolled}
      />

      {/* Scrollable body */}
      <div ref={scrollContainerRef} {...hairline.scrollProps} className="flex-1 overflow-y-auto min-h-0">
        {/* Index rail beside the single scrolling document (desktop) / jump
            menu above it (mobile).

            Left-anchored rather than centred, identically to SettingsView —
            see the full reasoning there. The two surfaces must move together:
            they are the same layout and the report named both. */}
        <div className="flex justify-start pl-6 max-md:pl-0 max-md:block">
          <SettingsRail
            sections={GLOBAL_SETTINGS_SECTIONS}
            containerRef={scrollContainerRef}
          />
          <div className="max-w-[720px] w-full min-w-0 py-8 px-6 max-md:px-4">

            {/* Leaving a field sends what was typed without waiting out the
                pause — same wrapper as SettingsView. */}
            <div onBlur={() => void autosave.flush()}>
            <SettingsGroup title={t('settings.group.general')}>
              <SettingsSection id="language" title={t('global.language')}>
                <Select
                  value={locale}
                  onChange={(e) => setLocale(e.target.value as typeof locale)}
                  className="w-full text-body bg-sidebar border border-border rounded-lg px-3 py-2 text-primary focus:outline-none focus:border-accent transition-all duration-150"
                >
                  {LOCALES.map((l) => (
                    <option key={l.code} value={l.code}>{l.label}</option>
                  ))}
                </Select>
              </SettingsSection>

              <SettingsSection id="appearance" title={t('appearance.title')}>
                <AppearanceSection />
              </SettingsSection>

              <SettingsSection
                id="performance-usage"
                title={t('settings.performance.title')}
                description={t('settings.performance.description')}
              >
                <Select
                  value={performanceUsage}
                  onChange={(e) => {
                    const mode = e.target.value as PerformanceUsageMode;
                    setPerformanceUsage(mode);
                    saveNow({ performance_usage: mode });
                  }}
                  className="w-full text-body bg-sidebar border border-border rounded-lg px-3 py-2 text-primary focus:outline-none focus:border-accent transition-all duration-150"
                >
                  <option value="compact">{t('settings.performance.compact')}</option>
                  <option value="detailed">{t('settings.performance.detailed')}</option>
                </Select>
              </SettingsSection>

              <SettingsSection
                id="about-you"
                title={t('global.aboutYou.label')}
                description={t('global.aboutYou.hint')}
              >
                <textarea
                  rows={4}
                  value={userPreferences}
                  onChange={(e) => {
                    setUserPreferences(e.target.value);
                    saveSoon({ user_preferences_content: e.target.value });
                  }}
                  placeholder={t('global.aboutYou.placeholder')}
                  disabled={loading}
                  className="w-full text-body bg-sidebar border border-border rounded-lg px-3 py-2 text-primary placeholder:text-muted focus:outline-none focus:border-accent transition-all duration-150 resize-y disabled:opacity-50"
                />
              </SettingsSection>

              <SettingsSection
                id="quick-tasks-workspace"
                title={t('global.scratch.label')}
                description={t('global.scratch.hint')}
              >
                <input
                  type="text"
                  value={scratchWorkspace}
                  onChange={(e) => {
                    setScratchWorkspace(e.target.value);
                    // An emptied field is not sent, as before: the daemon
                    // keeps its current workspace rather than taking ''.
                    if (e.target.value) saveSoon({ scratch_workspace: e.target.value });
                  }}
                  placeholder={t('global.scratch.placeholder')}
                  disabled={loading}
                  className="w-full text-body font-mono bg-sidebar border border-border rounded-lg px-3 py-2 text-primary placeholder:text-muted focus:outline-none focus:border-accent transition-all duration-150 disabled:opacity-50"
                />
              </SettingsSection>
            </SettingsGroup>

            <SettingsGroup title={t('settings.group.model')}>
              {/* Spec 082: the single global provider form is gone — this is
                  the flat credential-card list. Unlike the old mount it takes
                  a real `title`, because a list of cards has no disclosure
                  button of its own to act as the heading. */}
              <SettingsSection
                id="llm"
                title={t('cards.heading')}
                description={t('cards.intro')}
              >
                <CredentialCards providers={providers} />
              </SettingsSection>
            </SettingsGroup>

            <SettingsGroup title={t('settings.group.capabilities')}>
              {/* Connectors — global catalog + auth (spec 011 §0.2/§0.6, Task
                  E1). Title/badge/hint hoisted out of ConnectorSettings onto
                  the section, exactly as project settings does it for its own
                  connectors section. */}
              <SettingsSection
                id="connectors"
                title={t('connectors.heading')}
                suffix={<BetaBadge />}
                description={
                  <>
                    {t('connectors.global.hint')}
                    <span className="block mt-1.5">{t('connectors.betaNote')}</span>
                  </>
                }
              >
                <ConnectorSettings />
              </SettingsSection>

              {/* Global skills: keeper's own (every project), then the ones
                  already in the user's home folders, read-only. */}
              <SettingsSection
                id="skills"
                title={t('settings.skills.label')}
                description={t('global.skills.hint')}
              >
                <GlobalSkillsSettings />
              </SettingsSection>

              <SettingsSection
                id="sub-agents"
                title={t('global.subAgents.heading')}
                description={
                  <>
                    {t('subAgentSettings.intro')}
                    <span className="block mt-1.5">{t('subAgentSettings.installHint')}</span>
                    <span className="block mt-1.5">{t('subAgentSettings.credNote')}</span>
                    <span className="block mt-1.5">{t('subAgentSettings.loginNote')}</span>
                  </>
                }
              >
                <SubAgentSettings />
              </SettingsSection>

              <SettingsSection
                id="cloud"
                title={t('cloud.settings.title')}
                description={t('cloud.settings.description')}
              >
                <CloudExecutionSettings />
              </SettingsSection>
            </SettingsGroup>

            <SettingsGroup title={t('settings.group.device')}>
              <SettingsSection id="phone-pairing" title={t('settingsRail.phone')}>
                <PairPhone />
              </SettingsSection>
            </SettingsGroup>

            </div>

            <p className="text-caption text-secondary mt-12" data-testid="global-settings-autosave-hint">
              {t('settings.autosave.hint')}
            </p>
          </div>
        </div>
        {/* Sticky, so it must sit inside the scroll container. */}
        <AutosaveStatusPill
          status={autosave.status}
          error={autosave.error}
          onRetry={() => void autosave.retry()}
        />
      </div>
    </div>
  );
}
