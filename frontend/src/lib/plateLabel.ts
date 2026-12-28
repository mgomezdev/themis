/** What to call a job: the name the user gave it, else its plate number. */
export const plateLabel = (job: { name?: string | null; plate_number: number }) => job.name || `Plate ${job.plate_number}`;
