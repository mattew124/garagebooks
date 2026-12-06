**Every Microsoft sign-in uses `…/microsoft/callback`.** Connect mailbox asked for `…/onedrive/callback` on an older
registration. The old address is now gone for OneDrive too. Upgrade: existing sign-ins keep working; if the
registration only has `…/onedrive/callback`, add `…/microsoft/callback` as a **Web** redirect URI before the next
sign-in.
