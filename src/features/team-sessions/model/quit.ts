import { t } from "../../../shared/i18n";
import { confirmModal } from "../../../shared/model/confirm";
import type { QuitDecision } from "../../../shared/hooks/useQuitGuard";
import { teamSessions, useSpace, type OpenSession } from "../../../entities/space";
import { isSaving, processList, useProfile } from "../../../entities/profile";
import { settingsGet } from "../../../entities/settings";

/// Quit first saves and closes the team and synced profiles open here (lib.rs `exit_app`),
/// so the question names each one and what becomes of it. True: go on and quit.
export async function confirmOpenSessions(): Promise<boolean> {
  const open = await teamSessions();
  if (open.length === 0) return true;
  const teams = useSpace.getState().state?.teams ?? [];
  const note = (s: OpenSession) => {
    // A synced profile's team is the sync server's, not a team joined here.
    if (s.mine) return isSaving(s.profile_id) ? t("quitSessions.savingSynced") : t("quitSessions.synced");
    const team = teams.find((x) => x.id === s.team_id)?.name;
    // Closed already, its session still on its way: quitting waits for it.
    if (isSaving(s.profile_id)) return team ? t("quitSessions.saving", { team }) : t("quitSessions.savingUnnamed");
    return team ? t("quitSessions.team", { team }) : t("quitSessions.teamUnnamed");
  };
  const ok = await confirmModal({
    title: t("quitSessions.title"),
    message: open.length === 1 ? t("quitSessions.messageOne") : t("quitSessions.messageMany"),
    items: open.map((s) => ({ label: s.name, note: note(s) })),
    confirmLabel: t("quitSessions.confirm"),
  });
  return ok === true;
}

/// Full Quit decision: first checks open team/synced sessions, then (if
/// `close_profiles_on_quit` is off and local profiles are still running) lets
/// the operator choose between closing them, leaving them open, or cancelling.
export async function confirmQuit(): Promise<QuitDecision> {
  const teamOk = await confirmOpenSessions();
  if (!teamOk) return false;

  const closeOnQuit = await settingsGet()
    .then((s) => !!s.close_profiles_on_quit)
    .catch(() => false);
  if (closeOnQuit) {
    return { quit: true, closeProfiles: true };
  }

  const [running, openTeams] = await Promise.all([
    processList().catch(() => []),
    teamSessions().catch(() => []),
  ]);
  const teamIds = new Set(openTeams.map((s) => s.profile_id));
  const localRunning = running.filter((r) => !teamIds.has(r.profile_id));
  if (localRunning.length === 0) {
    return { quit: true, closeProfiles: false };
  }

  const profiles = useProfile.getState().profiles;
  const nameOf = (id: string) => profiles.find((p) => p.id === id)?.name || id;

  const choice = await confirmModal({
    title: t("quitProfiles.title"),
    message:
      localRunning.length === 1
        ? t("quitProfiles.messageOne")
        : t("quitProfiles.messageMany", { n: localRunning.length }),
    items: localRunning.map((r) => ({
      label: nameOf(r.profile_id),
      note: t("quitProfiles.runningNote"),
    })),
    buttons: [
      { label: t("confirm.cancel"), value: "cancel" },
      { label: t("quitProfiles.keepRunning"), value: "keep" },
      { label: t("quitProfiles.closeAll"), value: "close", danger: true },
    ],
  });

  if (choice === "close") return { quit: true, closeProfiles: true };
  if (choice === "keep") return { quit: true, closeProfiles: false };
  return false;
}
