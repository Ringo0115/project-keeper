// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * Spec 137 — the project's page registry.
 *
 * Chat is the project's only home; every other surface is a sub-page under
 * the shared PageToolbar (filled Back · `Project / … / Page`). A page is one
 * entry here plus one link that sets `route.page` — nothing becomes a tab
 * again. Where a new page goes (the user's rule, 2026-10-27):
 *
 * - something you SET UP → a Settings section, or a page under Settings
 *   (`parent: 'settings'`) once it outgrows a section;
 * - something that RUNS WITHOUT YOU → a page reached from a status line that
 *   shows its state (Tasks, from the line under the project title);
 * - something you LOOK AT WHILE WORKING → a view in the right panel, not a page.
 *
 * The parent chain itself lives in `route.ts` (`PROJECT_PAGE_PARENT`) so the
 * pure route helpers can walk it without importing React.
 */

import type { Dispatch, ReactNode, SetStateAction } from 'react';
import type { Project } from '../types';
import type { ProjectPage, ProjectRoute, Route } from '../route';
import type { StringKey } from '../i18n/strings';

export interface ProjectPageContext {
  project: Project;
  route: ProjectRoute;
  setRoute: Dispatch<SetStateAction<Route>>;
  /** What App handed ProjectDetail for this page (`pageContent[key]`). */
  content: ReactNode;
}

export interface ProjectPageDef {
  key: ProjectPage;
  /** The page's crumb and h1. */
  titleKey: StringKey;
  backTestId: string;
  titleTestId: string;
  /** Applied to the route when Back leaves this page for its parent. */
  backPatch?: Partial<ProjectRoute>;
  render: (ctx: ProjectPageContext) => ReactNode;
}

export const PROJECT_PAGES: Record<ProjectPage, ProjectPageDef> = {
  tasks: {
    key: 'tasks',
    titleKey: 'projectDetail.tab.queue',
    backTestId: 'tasks-back-button',
    titleTestId: 'tasks-title',
    // The page is the queue alone: the Queue | Automations switch and the
    // automations pane were removed (they were never wired to a real
    // scheduler).
    render: (ctx) => (
      <div className="flex flex-col h-full min-h-0" data-testid="tasks-page">
        <div className="flex-1 min-h-0 overflow-hidden">{ctx.content}</div>
      </div>
    ),
  },
  settings: {
    key: 'settings',
    titleKey: 'settingsModal.crumb',
    backTestId: 'settings-back-button',
    titleTestId: 'settings-modal-title',
    render: (ctx) => ctx.content,
  },
  pricing: {
    key: 'pricing',
    titleKey: 'pricing.title',
    backTestId: 'pricing-back-button',
    titleTestId: 'pricing-title',
    // Back from the pricing table lands on the Budget section it came from.
    backPatch: { settingsAnchor: 'budget' },
    render: (ctx) => ctx.content,
  },
};
