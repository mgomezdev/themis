/** The image URLs of the `PrinterThumb`s under `root`, in document order. */
export const thumbSrcs = (root: ParentNode = document.body) =>
  Array.from(root.querySelectorAll('[data-testid="printer-thumb"] img')).map(i => i.getAttribute('src'));
