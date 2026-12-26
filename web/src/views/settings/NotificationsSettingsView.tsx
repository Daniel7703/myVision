import {
  SingleSectionPage,
  type SettingsPageProps,
} from "@/views/settings/SingleSectionPage";

/**
 * Notifications settings page.
 *
 * Contains the notification settings, Web Push settings and the global
 * per-camera settings card. Channel status, kinds and configuration live on
 * the admin-only Channels page.
 */
export default function NotificationsSettingsView(props: SettingsPageProps) {
  return (
    <SingleSectionPage
      sectionKey="notifications"
      level="global"
      showSaveButton={false}
      {...props}
    />
  );
}
