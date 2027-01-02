# Operator guide

This guide covers the workflows available in the current Themis web app. Navigation and some controls depend on the active plugins, user role, and provider capabilities.

## Queue and jobs

The Queue shows active, queued, blocked, and recent jobs. Upload or select a model from the Files library to create a job. Configure its plate, eligible printers or printer-model targets, process profile, filament requirements, and optional order/project association. A job is sliced for the printer that claims it, by the printer's slicer: the default slicing plugin (Laminus today) unless you pick another for that printer in its editor (the choice appears once more than one slicer is enabled). If the chosen slicer is disabled, removed or down, that printer's jobs wait with a reason on the job; they are never sent to a different slicer. Eligible queued work is claimed automatically when a printer is available.

`blocked` means Themis cannot currently proceed (for example, no eligible ready printer, incompatible file, or slice failure); review the displayed reason and resolve it before retrying. `failed` records a terminal upload/start failure. A printer that has started a job waits for the operator to clear its plate and mark it ready before it can take another queued job. Use job details to inspect printer configurations, slice status, estimates, and available recovery actions.

Files that are already-sliced G-code are not sliced again. Themis surfaces compatibility information and warnings for these files; verify that the G-code is appropriate for the target machine before dispatch.

## Fleet and printers

Add printers using the models and connection fields provided by installed printer plugins. The Fleet view shows connection and print state, progress, camera and telemetry where supported, alarms, and whether the printer is waiting for plate clearance. Printer controls are capability-driven, so the available actions vary by integration. A disabled or unavailable printer plugin can leave its existing printer records dormant; re-enable or restore the integration to use them again.

Themis reserves the plate before sending a print command. If the printer's response is uncertain, the reservation stays in place. Check the printer, remove any part, and select **Ready for new work** once the printer is idle.

**Slicer profile per printer model.** Which slicer machine profile a printer slices with is set once per printer *model* under Settings → Printer models (button *Slicer profile*): the slicing provider suggests the likely profile and you confirm it once, or you pick it by hand. Every printer of that model then uses it, so ten identical printers need no per-printer entry. Adding a printer whose model has no profile yet asks for it in the wizard's *Slicer profile* step. You can also set a model's first profile in Edit printer, when it has none. Only a physical difference needs a per-printer setting: choose the printer's *Nozzle fitted* in Edit printer (leaving it on *Model default* follows the model). The list has the nozzles mapped for the model and the others the slicer knows for it; saving one of those adds its profile to the model without changing the default. After a temporary hotend swap, choose the new size, and a *Default process profile* that fits it (the form warns when the current one doesn't); choose the old ones again when you swap back. This changes only that printer, and the size it is sliced with changes too. A job already sliced for the old nozzle is blocked instead of started. If a model has no profile for a printer's nozzle, jobs for that printer stay blocked with "no machine profile for <model> <nozzle>" until you map it. Jobs set to run on "any printer of a model" match on the model, whatever nozzle each printer has.

Printer files and the printer console are separate views. Camera wall and printer snapshots require a camera capability and a reachable camera source. Camera streams are bounded by the server's configured stream limit.

## Files and filament

Files manages the model library, folders, search, tags, file details, and printer-model eligibility for pre-sliced files. Uploads are stored in Themis data storage. Switch between grid and list with the buttons beside the filters; Select all is always at the top of the files. The bin beside a folder's name deletes the folder once it is empty. A file's details hold its part name; a 3MF can hold several parts, and a part can be made of several of its objects (for example STLs you merged into one 3MF).

Parts is the part library. A part is printed, purchased, or an assembly of other parts (assemblies can contain assemblies). A printed part can have any number of files, or none yet; with several, mark one as the default. Link files from the part, or name the part in the file's details: both are the same link. Deleting a file never deletes its part. In a project's Items tab, switch from Files to Parts to add a single part, or to Assemblies to add everything in an assembly at once: you are asked for a file only when a part has several and no default, or when its default is missing on disk. Purchased parts, and printed parts without a file, are listed under Non-printed parts in Details; once the file exists, choose Print it there.

The Filament library appears when the active inventory provider advertises material or spool management capabilities. Spool tracking, profile links, label scanning, and inventory deduction depend on provider capabilities and settings.

Wherever you pick a spool or a filament you can also paste its link or label code (with Spoolman: the address of the spool's or filament's page, or the text of a printed label), or scan the label's QR code with the camera button. A spool's code picks that spool, or in a job, order or project fills in its maker, type, subtype and color. A filament's link lists the spools you have of it. Browsers only allow live scanning when Themis is opened over https; otherwise the camera button takes a photo of the code instead. Links to shops or manufacturers are not recognized.

On an Android phone, in Chrome and with Themis opened over https, the same places also have an NFC button. Hold the phone to the tag on a spool to pick that spool. The first time Themis sees a tag it asks which spool it is on and remembers it. This uses only the tag's serial number, so the tag's content does not matter and nothing is written to it. A spool can have several tags. Chrome cannot read tags with a maker's own protection, such as Bambu Lab's and Snapmaker's; use the QR code for those.

With Spoolman, the link is saved in the spool's `card_uids` custom field, which Themis creates if it is missing. The Snapmaker U1 extended firmware uses the same field, so a tag linked in Themis is recognized by the printer and the other way round. Keep the firmware's *Spoolman Tag Storage* on *Card UIDs* (its default); Themis does not read Spoolman's own tags.

## Orders, projects, and customers

Orders group work and expose their linked jobs. Projects organize parts, quantities, materials and reference links; project generation can prepare print jobs and associate them with an order when Laminus and the required profiles are available. Project detail also provides labor and payment records where enabled.

Customers have customer records and a restricted portal account. Customers see only the portal data associated with their account. Public project sharing uses an unguessable share link and is separate from customer sign-in. Treat shared links as access credentials.

## Maintenance, alarms, and analytics

Maintenance items can be scheduled using the supported date, completed-job-count, or print-time triggers. Fleet status surfaces due work. Alarms records printer-reported events and their resolution state. Analytics summarizes recorded fleet and job activity; its values depend on the history Themis has retained.

## Settings

Settings covers workshop and queue preferences, administrator account and local access, API keys, notifications and webhooks, printer/plugin management, inventory configuration, tags, maintenance, and data export/import options. Exact sections depend on installed plugins and capabilities. API keys should be granted only the scopes required by their integration; see [Integrations](integrations.md).
