/** What to call a job: the name the user gave it, else which of its project's plates it is, else its plate in the file. */
export const plateLabel = (job: {
  name?: string | null; plate_number: number; project_plate_number?: number | null; project_plate_count?: number | null;
}) => job.name || (job.project_plate_number != null
  ? `Plate ${job.project_plate_number} of ${job.project_plate_count}`
  : `Plate ${job.plate_number}`);
