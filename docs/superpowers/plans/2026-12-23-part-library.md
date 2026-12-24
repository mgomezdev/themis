# Part library: strategy and plan

Asked for: parts that exist on their own (printed, purchased, or not modelled yet), linked to any number of files, grouped into
assemblies, and brought into projects. This is the recommended design; the branch `feature/part-library` implements it.

## Strategy

**A part is the thing; a file is one way to make it.** The library holds parts by name. Files, projects and assemblies point at
parts. Nothing about a part depends on a file being there.

| Kind | What it is | Holds | In a project it becomes |
|---|---|---|---|
| Printed | made here | 0..n files, optionally a default | print items; without a file, a line that says so |
| Purchased | bought in (screws, magnets) | supplier, part number, link, unit cost | a non-printed part with its cost |
| Assembly | made of other parts, nested if wanted | parts × quantity | everything in it, quantities multiplied |

### Options weighed

| Option | For | Against |
|---|---|---|
| Names on files only (what the file manager branch adds) | smallest | a part disappears with its file; no purchased parts, no assemblies |
| Separate tables for printed, purchased and assembly | strict | every list, picker and assembly row has to join three things; changing a part's kind means moving it |
| **One `parts` table with a kind, links in their own tables (chosen)** | a part keeps its identity when files come and go; one picker, one screen; an assembly row is just part → part | rules per kind live in code (`services/part_library.py`) |
| Use an external PDM / the 3MF's own metadata | no schema | needs a service or breaks on re-export |

### Rules

1. A part's name is unique (case and spacing ignored), so a name typed on a file always means one part.
2. A file, or a plate / object of a 3MF, makes one part. A part can have many files, and several objects of one 3MF can together
   be one part (STLs merged into one 3MF). They come into a project together. The whole file and pieces of it can't both be linked. Nor can one part be a plate and an object of the same file: the object could print twice.
3. Files belong to printed parts, contents to assemblies. Changing kind is refused while the old kind's links are still there.
4. The default file is a column on the part, so there can't be two. It must be one of the part's files; unlinking or deleting the
   file clears it.
5. Choosing the file: the default; else the only one linked; else the person picks. A missing file is never picked, and never
   swapped for another one without asking. A library scan while a drive is away keeps the links.
6. No file is normal. The part comes into the project as a non-printed line marked "Not printed yet", Review shows a note, and nothing
   blocks. "Print it" on that line turns it into print items once a file is linked.
7. An assembly can't contain itself at any depth (checked on save). Reading stops at a repeat anyway, so bad data can't hang it.
8. A part that comes up twice in an assembly is one line with the total: sum over every route of the product of quantities.
9. Deleting a file removes the link, not the part. Deleting a part leaves its files and what projects already hold. A part used in
   an assembly can't be deleted until it is taken out there.
10. A project copies what it needs (file, quantity, cost) and remembers the part. Later edits to a part or assembly don't change
    projects that already exist.

### Next steps, not built

- Stock counts for purchased parts, and a shopping list across projects.
- "Save this project as an assembly".
- Revisions of a part (today: link the new file and make it the default).
- Updating open projects when an assembly changes.

## Implementation

Backend: v103 creates `parts`, `part_files`, `part_components`, adds `library_part_id` to `project_items` and `project_parts`, moves
the names of v102 `file_parts` into parts and drops that table. `services/part_library.py` owns every rule; `services/file_parts.py`
keeps the file side (`/files/{id}/parts`) on the same tables. Routes under `/api/v1/parts` (scopes `files:*`: it is library data):
list, create, read, patch, delete, `PUT /files`, `PUT /components`, `GET /contents` (what choosing the part brings in).

Frontend: Parts in the sidebar (`/parts`, `/parts/:id`); the file details link to their part; the Project Builder's Items tab gets a
Files / Parts switch, with a file choice only when one is needed.

## Properties tested

- at most one default, always one of the part's files, after any mix of link, unlink, rename and file delete
- no save can create a loop; reading a loop written by hand ends
- assembly totals equal an independent count over all routes, for random nested assemblies
- a part without files, with a missing file, or whose file was just deleted never makes a request fail
