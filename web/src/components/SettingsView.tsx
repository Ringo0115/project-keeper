// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { useState, useRef, useEffect, useCallback } from 'react';
import type {
  NotificationPrefs,
  Project,
  ProjectUpdateRequest,
} from '../types';
import { api, BASE_URL, isRelayMode, ApiError } from '../config';
import { useWebSocket } from '../hooks/useWebSocket';
import CardList from './CardList';
import MigrationNoteBanner from './MigrationNoteBanner';
import { useCredentialCards } from '../hooks/useCredentialCards';
import { useAutosave } from '../hooks/useAutosave';
import AutosaveStatusPill from './AutosaveStatusPill';
import { type SubAgentMemoryEntry } from './SubAgentMemoryCard';
import { type InstalledSubAgent } from './SubAgentToggleList';
import SubAgentCard from './SubAgentCard';
import ProjectConnectorToggles from './ProjectConnectorToggles';
import BetaBadge from './BetaBadge';
import type { GlobalSkillsResponse } from '../types';
import SettingsRail, {
  scrollToSettingsSection,
  type SettingsRailSection,
} from './SettingsRail';
import SettingsSection, { SettingsGroup, LabelWithHint } from './SettingsSection';
import { SkillRow, SkillUpload } from './SkillList';
import MakeGlobalSkillButton from './MakeGlobalSkillButton';
import { useT } from '../i18n/useT';

interface SkillMeta {
  name: string;
  description: string;
  path: string;
  dir_name: string;
}

interface SettingsViewProps {
  project: Project;
  /** Persist a partial update of THIS project. Called for every edit —
   *  the page has no Save button — so it must be bound to `project`. */
  onSave: (data: ProjectUpdateRequest) => Promise<unknown> | void;
  onDelete: () => void;
  /**
   * Optional section to scroll into view on mount — any `data-settings-section`
   * id (P3-G: the header budget corner deep-links here with 'budget').
   * Consumed once via the shared section-scroll mechanism.
   */
  scrollToSection?: string;
}

/**
 * Index-rail entries for the project settings document (spec 011 §0.8).
 * Conditional groups (scratch/relay-gated) and the reserved 'connectors' id
 * (section lands in a later wave) only get a rail entry once a matching
 * data-settings-section element actually exists in the DOM.
 *
 * `groupKey` mirrors the `SettingsGroup` chapters in the document below, so
 * the rail reads as the same five chapters rather than fourteen flat peers.
 * The array order must stay in step with DOM order — the rail renders in DOM
 * order, and a group whose entries were interleaved would print twice.
 */
export const PROJECT_SETTINGS_SECTIONS: SettingsRailSection[] = [
  { id: 'agent-name', labelKey: 'createProject.agentName.label', groupKey: 'settings.group.project' },
  { id: 'verify', labelKey: 'settings.verify.label', groupKey: 'settings.group.project' },
  { id: 'sub-agents', labelKey: 'settings.subAgents.label', groupKey: 'settings.group.capabilities' },
  { id: 'skills', labelKey: 'settings.skills.label', groupKey: 'settings.group.capabilities' },
  { id: 'connectors', labelKey: 'settingsRail.connectors', groupKey: 'settings.group.capabilities' },
  { id: 'llm', labelKey: 'cards.project.heading', groupKey: 'settings.group.model' },
  { id: 'notifications', labelKey: 'settings.notifications.label', groupKey: 'settings.group.preferences' },
  // No groupKey: a one-entry chapter whose heading repeats the entry is noise.
  { id: 'danger', labelKey: 'settings.danger.title' },
];


export default function SettingsView({
  project,
  onSave,
  onDelete,
  scrollToSection,
}: SettingsViewProps) {
  const t = useT();
  // Scroll container ref — SettingsRail scopes section discovery, scrollspy,
  // and jump-scrolls to this element; the anchor deep-link shares it.
  const scrollContainerRef = useRef<HTMLDivElement>(null);

  // Deep-link: when opened with a section anchor (e.g. 'budget' from the
  // header corner click), scroll it into view once via the shared section
  // scroll mechanism. Best-effort — no-op in jsdom or for unknown ids.
  useEffect(() => {
    if (scrollToSection && scrollContainerRef.current) {
      scrollToSettingsSection(scrollContainerRef.current, scrollToSection);
    }
  }, [scrollToSection]);
  const [agentName, setAgentName] = useState(project.agent_name || project.name);
  // Every edit saves itself: clicks at once, typing after a pause or when the
  // field loses focus. There is no Save button — it made the card picker (and
  // everything else here) look applied when it was not (2026-09-19).
  const autosave = useAutosave<ProjectUpdateRequest>(onSave);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [notifPrefs, setNotifPrefs] = useState<NotificationPrefs>(
    project.notification_prefs || {},
  );

  // Skills state
  const [skills, setSkills] = useState<SkillMeta[]>([]);
  // Lowercased names + folder names of keeper's global skills, so a project
  // skill already shared with all projects shows as such after a reload.
  const [globalSkillNames, setGlobalSkillNames] = useState<Set<string>>(() => new Set());
  const [skillError, setSkillError] = useState('');
  const [skillSuccess, setSkillSuccess] = useState('');
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  // Sub-agent MEMORY.md state
  const [memoryEntries, setMemoryEntries] = useState<SubAgentMemoryEntry[]>([]);
  const [memoryError, setMemoryError] = useState('');

  // Sub-agent enable/disable state. The installed list comes from the
  // memory listing (one entry per installed agent, with `ready` — spec 136
  // C.3); the denylist is per-project.
  // Until that first reply the section's empty state must not double as its
  // loading state and tell the user they have no sub-agents (bug #36).
  const [loadingSubAgents, setLoadingSubAgents] = useState(!project.is_scratch);
  const [disabledSubAgents, setDisabledSubAgents] = useState<string[]>(
    project.disabled_sub_agents ?? [],
  );
  const [subAgentDeploymentInstructions, setSubAgentDeploymentInstructions] = useState(
    project.sub_agent_deployment_instructions ?? '',
  );
  const formatVerifyCommands = (commands: string[][] | undefined) =>
    (commands ?? []).map((cmd) => JSON.stringify(cmd)).join('\n');
  const [verifyCommandsText, setVerifyCommandsText] = useState(() =>
    formatVerifyCommands(project.verify_commands),
  );
  const [verifyCommandsError, setVerifyCommandsError] = useState('');
  const [verifyMaxRetries, setVerifyMaxRetries] = useState(
    String(project.verify_max_retries ?? 2),
  );
  const [verifyTimeoutSeconds, setVerifyTimeoutSeconds] = useState(
    String(project.verify_timeout_seconds ?? 120),
  );
  const [verifyDeadlineSeconds, setVerifyDeadlineSeconds] = useState(
    String(project.verify_deadline_seconds ?? 300),
  );

  // Per-project connector enablement (spec 011 §0.2 — authenticate globally,
  // enable per project). Saved on each flip, like every other project field;
  // the toggles component only reads/writes this state.
  const [enabledConnectors, setEnabledConnectors] = useState<string[]>(
    project.enabled_connectors ?? [],
  );

  // The credential card this project runs on (spec 082). `null` follows the
  // global default and is a value in its own right, not "unset". The provider
  // REGISTRY is no longer fetched here: a card already resolves provider,
  // endpoint and protocol, so this screen has no provider list to render.
  const [cardId, setCardId] = useState<string | null>(project.card_id ?? null);
  // The project surface now renders the same CardList as Global Settings,
  // so it needs the same two mutation hooks (a delete or a test here
  // updates the one shared list).
  const { cards, defaultCardId, loading: cardsLoading, refresh: refreshCards,
          applyCard } = useCredentialCards();

  const pid = project.project_id;

  // Fetch project detail (with disk content) on mount / project change
  useEffect(() => {
    let cancelled = false;
    setLoadingDetail(true);
    api<Project>(`/api/v2/projects/${encodeURIComponent(pid)}`)
      .then((detail) => {
        if (cancelled) return;
        if (Array.isArray(detail.enabled_connectors)) {
          setEnabledConnectors(detail.enabled_connectors);
        }
        setSubAgentDeploymentInstructions(detail.sub_agent_deployment_instructions ?? '');
        setVerifyCommandsText(formatVerifyCommands(detail.verify_commands));
        setVerifyMaxRetries(String(detail.verify_max_retries ?? 2));
        setVerifyTimeoutSeconds(String(detail.verify_timeout_seconds ?? 120));
        setVerifyDeadlineSeconds(String(detail.verify_deadline_seconds ?? 300));
      })
      .catch(() => {
        // On error, leave textareas with current (likely empty) values
      })
      .finally(() => {
        if (!cancelled) setLoadingDetail(false);
      });
    return () => { cancelled = true; };
  }, [pid]);

  const fetchSkills = useCallback(async () => {
    if (project.is_scratch) return;
    try {
      const data = await api<SkillMeta[]>(
        `/api/v2/projects/${encodeURIComponent(pid)}/skills`,
      );
      setSkills(data);
    } catch {
      // silently ignore — skills section just shows empty
    }
    try {
      const all = await api<GlobalSkillsResponse>('/api/v2/skills');
      const names = new Set<string>();
      for (const g of all?.groups ?? []) {
        if (g.source !== 'global') continue;
        for (const s of g.skills) {
          names.add(s.name.toLowerCase());
          names.add(s.dir_name.toLowerCase());
        }
      }
      setGlobalSkillNames(names);
    } catch {
      // No list = every row offers the share action; a copy then answers 409.
    }
  }, [pid, project.is_scratch]);

  useEffect(() => {
    fetchSkills();
  }, [fetchSkills]);

  // Load sub-agent MEMORY.md list. Re-runs whenever the project changes
  // (which includes when disabled_sub_agents has been edited and saved
  // via the parent — the parent re-fetches and passes a fresh project).
  // Scratch projects don't delegate to sub-agents, so skip.
  const fetchMemories = useCallback(async () => {
    if (project.is_scratch) {
      setLoadingSubAgents(false);
      return;
    }
    setMemoryError('');
    try {
      const data = await api<SubAgentMemoryEntry[]>(
        `/api/v2/projects/${encodeURIComponent(pid)}/sub-agent-memory`,
      );
      setMemoryEntries(data);
    } catch (e) {
      setMemoryError(e instanceof ApiError ? e.detail : t('settings.subAgentMemories.loadError'));
    } finally {
      // Both outcomes, or a failed read wedges the section in "checking…".
      setLoadingSubAgents(false);
    }
  }, [pid, project.is_scratch]);

  useEffect(() => {
    fetchMemories();
  }, [fetchMemories]);

  // Spec 136 A.2: the daemon serves its last sweep at once and announces a
  // background sweep that changed something; catch up without the spinner.
  const ws = useWebSocket();
  useEffect(() => {
    const onUpdated = () => { void fetchMemories(); };
    ws.on('sub_agents.updated', onUpdated);
    return () => { ws.off('sub_agents.updated', onUpdated); };
  }, [ws, fetchMemories]);

  // One card per installed sub-agent, so the user can enable/disable each
  // for THIS project. An older daemon sends no `ready`: treat as ready.
  const installedSubAgents: InstalledSubAgent[] = memoryEntries.map((e) => ({
    slug: e.agent_slug, name: e.agent_name, ready: e.ready ?? true,
  }));

  const { saveNow, saveSoon } = autosave;

  const handleToggleSubAgent = useCallback((slug: string, enabled: boolean) => {
    const next = enabled
      ? disabledSubAgents.filter((s) => s !== slug)
      : disabledSubAgents.includes(slug) ? disabledSubAgents : [...disabledSubAgents, slug];
    setDisabledSubAgents(next);
    saveNow({ disabled_sub_agents: next });
  }, [disabledSubAgents, saveNow]);

  async function handleDeleteSkill(dirName: string) {
    setSkillError('');
    try {
      await api(`/api/v2/projects/${encodeURIComponent(pid)}/skills/${encodeURIComponent(dirName)}`, {
        method: 'DELETE',
      });
      await fetchSkills();
    } catch (e) {
      setSkillError(e instanceof ApiError ? e.detail : t('settings.skills.deleteError'));
    }
  }

  async function handleSkillUpload(file: File) {
    setSkillError('');
    setSkillSuccess('');
    setUploading(true);
    try {
      const form = new FormData();
      form.append('file', file);
      const base = isRelayMode ? window.location.origin : BASE_URL;
      const url = `${base}/api/v2/projects/${encodeURIComponent(pid)}/skills`;
      const headers: Record<string, string> = {};
      if (isRelayMode) {
        const token = localStorage.getItem('relay_jwt');
        if (token) headers['Authorization'] = `Bearer ${token}`;
      }
      const resp = await fetch(url, { method: 'POST', body: form, headers });
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({ detail: t('settings.skills.uploadError') }));
        throw new Error(body.detail || `HTTP ${resp.status}`);
      }
      setSkillSuccess(t('settings.skills.added'));
      setTimeout(() => setSkillSuccess(''), 2000);
      await fetchSkills();
    } catch (e) {
      setSkillError(e instanceof Error ? e.message : t('settings.skills.uploadError'));
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  }

  function handleCardChange(next: string | null) {
    setCardId(next);
    // Always PRESENT, null included: null is the explicit "follow the global
    // default card", and the daemon applies the field whenever it is in the
    // body. An `|| undefined` here would make "back to default" unsavable —
    // the wart spec 072 left behind on the old key field.
    saveNow({ card_id: next });
  }

  function handleDelete() {
    onDelete();
  }

  // Index the per-project memory entries by slug so the merged sub-agent
  // cards can look up each agent's MEMORY.md state in O(1).
  const memoryBySlug = new Map(
    memoryEntries.map((e) => [e.agent_slug, e]),
  );

  return (
    <div ref={scrollContainerRef} className="h-full overflow-y-auto">
    {/* Index rail beside the single scrolling document (desktop) / jump menu
        above it (mobile). One document, one Save — no pagination.

        Anchored LEFT, not centred. The rail + 720px column is a fixed 896px
        unit; centring it put half the slack on each side, so at a 1733px
        window (1473px pane) there were 288px of dead space to the LEFT of the
        rail — a navigation column floating in the middle of nowhere, detached
        from the nav column it conceptually continues. Anchoring turns that
        slack into one right-hand page margin, which is what a margin is.
        `pl-6` + the rail's own `pl-6` puts the first rail label 48px off the
        pane edge. At the 1200x800 default window (`desktop/main.py:1002`) the
        pane is 940px and this is visually identical to the old centring —
        which is why a flat max-w bump was the wrong fix: it would have
        regressed the default size to fix the maximised one.

        `max-md:pl-0` because below md this container is `block`, where the
        padding would stack on the content's own `max-md:px-4` and make the
        mobile page asymmetric (40px left, 16px right). */}
    <div className="flex justify-start pl-6 max-md:pl-0 max-md:block">
    <SettingsRail
      sections={PROJECT_SETTINGS_SECTIONS}
      containerRef={scrollContainerRef}
    />
    <div className="max-w-[720px] w-full min-w-0 py-8 px-6 max-md:px-4">
      {/* A div, not a <form>: nothing here submits, and a form around the
          card dialog is what made adding a card reload the app. Leaving any
          field sends what was typed in it. */}
      <div onBlur={() => void autosave.flush()}>
        <SettingsGroup title={t('settings.group.project')}>
        {/* Agent Name */}
        <SettingsSection id="agent-name" title={t('createProject.agentName.label')}>
          <input
            type="text"
            value={agentName}
            onChange={(e) => {
              setAgentName(e.target.value);
              saveSoon({ agent_name: e.target.value });
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') void autosave.flush();
            }}
            placeholder={t('settings.agentName.placeholder')}
            className="w-full text-body bg-sidebar border border-border rounded-lg px-3 py-2 text-primary placeholder:text-muted focus:outline-none focus:border-accent transition-all duration-150"
          />
        </SettingsSection>

        {/* Project Goals and Project Instructions were removed: neither was
            consumed by the runtime. Routing rules below are the live field. */}

        <SettingsSection
          id="verify"
          title={t('settings.verify.label')}
          description={t('settings.verify.hint')}
        >
          <LabelWithHint
            htmlFor="verify-commands"
            hint={t('settings.verify.commands.hint')}
          >
            {t('settings.verify.commands.label')}
          </LabelWithHint>
          <textarea
            id="verify-commands"
            rows={3}
            value={verifyCommandsText}
            disabled={loadingDetail}
            placeholder={loadingDetail
              ? t('settings.loading')
              : t('settings.verify.commands.placeholder')}
            onChange={(e) => {
              setVerifyCommandsText(e.target.value);
              setVerifyCommandsError('');
            }}
            onBlur={() => {
              const lines = verifyCommandsText
                .split(/\r?\n/)
                .map((line) => line.trim())
                .filter(Boolean);
              const parsed: string[][] = [];
              for (const line of lines) {
                try {
                  const value = JSON.parse(line);
                  if (
                    !Array.isArray(value) ||
                    !value.length ||
                    !value.every((part) => typeof part === 'string' && part.length > 0)
                  ) {
                    throw new Error('argv');
                  }
                  parsed.push(value);
                } catch {
                  setVerifyCommandsError(t('settings.verify.commands.invalid'));
                  return;
                }
              }
              setVerifyCommandsError('');
              saveNow({ verify_commands: parsed });
            }}
            className="w-full text-body bg-sidebar border border-border rounded-lg px-3 py-2 text-primary placeholder:text-muted focus:outline-none focus:border-accent transition-all duration-150 resize-y disabled:opacity-50 font-mono"
          />
          {verifyCommandsError && (
            <p className="text-caption text-error mt-1">{verifyCommandsError}</p>
          )}
          <div className="grid grid-cols-3 gap-3 mt-3">
            <label className="flex flex-col gap-1 text-caption text-secondary">
              {t('settings.verify.maxRetries.label')}
              <input
                type="number"
                min={0}
                value={verifyMaxRetries}
                onChange={(e) => {
                  setVerifyMaxRetries(e.target.value);
                  const value = Number(e.target.value);
                  if (Number.isInteger(value) && value >= 0) {
                    saveSoon({ verify_max_retries: value });
                  }
                }}
                className="text-body bg-sidebar border border-border rounded-lg px-3 py-2 text-primary focus:outline-none focus:border-accent"
              />
            </label>
            <label className="flex flex-col gap-1 text-caption text-secondary">
              {t('settings.verify.timeout.label')}
              <input
                type="number"
                min={1}
                value={verifyTimeoutSeconds}
                onChange={(e) => {
                  setVerifyTimeoutSeconds(e.target.value);
                  const value = Number(e.target.value);
                  if (Number.isInteger(value) && value >= 1) {
                    saveSoon({ verify_timeout_seconds: value });
                  }
                }}
                className="text-body bg-sidebar border border-border rounded-lg px-3 py-2 text-primary focus:outline-none focus:border-accent"
              />
            </label>
            <label className="flex flex-col gap-1 text-caption text-secondary">
              {t('settings.verify.deadline.label')}
              <input
                type="number"
                min={1}
                value={verifyDeadlineSeconds}
                onChange={(e) => {
                  setVerifyDeadlineSeconds(e.target.value);
                  const value = Number(e.target.value);
                  if (Number.isInteger(value) && value >= 1) {
                    saveSoon({ verify_deadline_seconds: value });
                  }
                }}
                className="text-body bg-sidebar border border-border rounded-lg px-3 py-2 text-primary focus:outline-none focus:border-accent"
              />
            </label>
          </div>
        </SettingsSection>

        </SettingsGroup>

        <SettingsGroup title={t('settings.group.capabilities')}>
        {/* Sub-Agents — merged per-agent card: enable toggle + auth badge +
            memory summary in the header, MEMORY.md editor as the expandable
            body. One card per installed sub-agent (a disabled one is dimmed
            but still expandable). */}
        {!project.is_scratch && (
          <SettingsSection
            id="sub-agents"
            title={t('settings.subAgents.label')}
            description={t('settings.subAgents.hint')}
          >
            <div className="mt-4">
              <LabelWithHint
                htmlFor="sub-agent-deployment-instructions"
                hint={t('settings.subAgents.deploymentInstructions.hint')}
              >
                {t('settings.subAgents.deploymentInstructions.label')}
              </LabelWithHint>
            </div>
            <textarea
              id="sub-agent-deployment-instructions"
              rows={4}
              maxLength={4000}
              value={subAgentDeploymentInstructions}
              onChange={(e) => {
                setSubAgentDeploymentInstructions(e.target.value);
                saveSoon({ sub_agent_deployment_instructions: e.target.value });
              }}
              disabled={loadingDetail}
              placeholder={loadingDetail
                ? t('settings.loading')
                : t('settings.subAgents.deploymentInstructions.placeholder')}
              className="w-full text-body bg-sidebar border border-border rounded-lg px-3 py-2 mb-3 text-primary placeholder:text-muted focus:outline-none focus:border-accent transition-all duration-150 resize-y disabled:opacity-50"
            />

            {memoryError && (
              <p className="text-caption text-error mb-2">{memoryError}</p>
            )}

            {loadingSubAgents ? (
              <p className="text-caption text-secondary italic">
                {t('settings.subAgents.loading')}
              </p>
            ) : installedSubAgents.length === 0 ? (
              <p className="text-caption text-secondary italic">
                {t('settings.subAgents.installHint')}
              </p>
            ) : (
              <>
                <div className="flex flex-col gap-2">
                  {installedSubAgents.map((agent) => (
                    <SubAgentCard
                      key={agent.slug}
                      projectId={pid}
                      agentName={agent.name}
                      slug={agent.slug}
                      enabled={!disabledSubAgents.includes(agent.slug)}
                      ready={agent.ready ?? true}
                      memory={memoryBySlug.get(agent.slug)}
                      onToggle={handleToggleSubAgent}
                      onMemorySaved={fetchMemories}
                    />
                  ))}
                </div>
                <p className="text-micro text-secondary mt-1.5 italic">
                  {t('settings.subAgents.installHint')}
                </p>
              </>
            )}
          </SettingsSection>
        )}

        {/* Skills */}
        {!project.is_scratch && (
          <SettingsSection
            id="skills"
            title={t('settings.skills.label')}
            description={t('settings.skills.hint')}
          >
            {skillError && (
              <p className="text-caption text-error mb-2">{skillError}</p>
            )}
            {skillSuccess && (
              <p className="text-caption text-success mb-2">{skillSuccess}</p>
            )}

            {skills.length > 0 ? (
              <div className="space-y-2 mb-3">
                {skills.map((s) => (
                  <SkillRow
                    key={s.name}
                    name={s.name}
                    description={s.description}
                    onDelete={() => handleDeleteSkill(s.dir_name || s.name)}
                    actions={
                      <MakeGlobalSkillButton
                        projectId={pid}
                        dirName={s.dir_name || s.name}
                        name={s.name}
                        onMessage={setSkillError}
                        alreadyGlobal={
                          globalSkillNames.has(s.name.toLowerCase()) ||
                          globalSkillNames.has((s.dir_name || s.name).toLowerCase())
                        }
                        testId={`make-global-${s.dir_name || s.name}`}
                      />
                    }
                  />
                ))}
              </div>
            ) : (
              <p className="text-caption text-secondary italic mb-3">
                {t('settings.skills.empty')}
              </p>
            )}

            <SkillUpload ref={fileInputRef} uploading={uploading} onFile={handleSkillUpload} />
          </SettingsSection>
        )}

        {/* Connectors — per-project enablement (spec 011 §0.2/§0.6, Task E1).
            One switch per globally-connected connector; a flip saves
            enabled_connectors at once. Mounting this fills
            the reserved 'connectors' rail entry. */}
        <SettingsSection
          id="connectors"
          title={t('connectors.heading')}
          suffix={<BetaBadge />}
          description={t('connectors.project.hint')}
        >
          <ProjectConnectorToggles
            enabledConnectors={enabledConnectors}
            onChange={(ids) => {
              setEnabledConnectors(ids);
              saveNow({ enabled_connectors: ids });
            }}
          />
        </SettingsSection>
        </SettingsGroup>

        <SettingsGroup title={t('settings.group.model')}>
        {/* Spec 082: one card picker replaces the provider/model/endpoint/key
            override. A project stores a card id and nothing else, so there is
            no longer a subset of fields for the daemon to pair wrongly. */}
        <SettingsSection
          id="llm"
          title={t('cards.project.heading')}
          description={t('cards.project.hint')}
        >
          <MigrationNoteBanner note={project.migration_note} cards={cards} />
          {/* The same list Global Settings shows: same rows, same highlight,
              same three actions. Here the highlight means "this project runs
              on it"; there it means "this is the default". */}
          <CardList
            mode="project"
            cards={cards}
            defaultCardId={defaultCardId}
            value={cardId}
            onChange={handleCardChange}
            loading={cardsLoading}
            onRefresh={refreshCards}
            onCardUpdated={applyCard}
            showAdd
            data-testid="project-card-picker"
          />
        </SettingsSection>

        </SettingsGroup>

        {/* Notification Preferences (remote mode only). The chapter renders
            only while it has a section — otherwise the bare heading is noise. */}
        {!project.is_scratch && isRelayMode && (
          <SettingsGroup title={t('settings.group.preferences')}>
            <SettingsSection
              id="notifications"
              title={t('settings.notifications.label')}
              description={t('settings.notifications.hint')}
            >
              <div className="space-y-2">
                {([
                  { key: 'task_completed', labelKey: 'settings.notifications.taskCompleted' },
                  { key: 'errors', labelKey: 'settings.notifications.errors' },
                  { key: 'agent_messages', labelKey: 'settings.notifications.agentMessages' },
                  { key: 'trigger_started', labelKey: 'settings.notifications.triggerStarted' },
                ] as const).map(({ key, labelKey }) => (
                  <label key={key} className="flex items-center gap-2 cursor-pointer max-md:min-h-[44px]">
                    <input
                      type="checkbox"
                      checked={notifPrefs[key] ?? (key !== 'trigger_started')}
                      onChange={(e) => {
                        const updated = { ...notifPrefs, [key]: e.target.checked };
                        setNotifPrefs(updated);
                        saveNow({ notification_prefs: updated });
                      }}
                      className="rounded border-border accent-accent"
                    />
                    <span className="text-body text-primary">{t(labelKey)}</span>
                  </label>
                ))}
              </div>
              <p className="text-caption text-secondary mt-2 italic">
                {t('settings.notifications.approvalNote')}
              </p>
            </SettingsSection>
          </SettingsGroup>
        )}

        <p className="text-caption text-secondary mt-12" data-testid="settings-autosave-hint">
          {t('settings.autosave.hint')}
        </p>
      </div>

      {/* Danger zone */}
      {!project.is_scratch && (
        <div data-settings-section="danger" className="mt-12 border border-error/30 rounded-lg p-6 scroll-mt-4">
          <h3 className="text-title font-semibold text-error mb-2">{t('settings.danger.title')}</h3>
          <p className="text-body text-secondary mb-4">
            {t('settings.danger.body')}
          </p>
          {!confirmingDelete ? (
            <button
              onClick={() => setConfirmingDelete(true)}
              className="text-body font-medium text-error border border-error/40 rounded-lg px-4 py-2 hover:bg-error/5 transition-all duration-150 max-md:w-full max-md:min-h-[44px]"
            >
              {t('settings.danger.delete')}
            </button>
          ) : (
            <div className="flex gap-2">
              <button
                onClick={handleDelete}
                className="text-body font-medium text-white bg-error rounded-lg px-4 py-2 hover:bg-error/90 transition-all duration-150 max-md:min-h-[44px]"
              >
                {t('settings.danger.confirmDelete')}
              </button>
              <button
                onClick={() => setConfirmingDelete(false)}
                className="text-body font-medium text-secondary border border-border rounded-lg px-4 py-2 hover:bg-sidebar transition-all duration-150 max-md:min-h-[44px]"
              >
                {t('settings.danger.cancel')}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
    </div>
    <AutosaveStatusPill
      status={autosave.status}
      error={autosave.error}
      onRetry={() => void autosave.retry()}
    />
    </div>
  );
}
