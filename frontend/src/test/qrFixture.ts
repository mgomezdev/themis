import { vi } from 'vitest';

/** The modules of a real QR code for `QR_TEXT` (`#` = dark), so decoding is tested with the real decoder. */
export const QR_TEXT = 'http://spoolman.test/spool/show/12';
const MODULES = [
  '#######.#..##..###....#######',
  '#.....#...##.##.#...#.#.....#',
  '#.###.#.#####.#####.#.#.###.#',
  '#.###.#..#..#.#..##.#.#.###.#',
  '#.###.#..#..####..#...#.###.#',
  '#.....#.#####..#.##.#.#.....#',
  '#######.#.#.#.#.#.#.#.#######',
  '..............###.###........',
  '#.#...##..#####.#...#..#..#.#',
  '#.#..#..##.####..#.#..##...##',
  '#.#.#.##..#.#..##..##..####.#',
  '........##.###.#..#.##.##....',
  '...#####.##.##.#...#..##....#',
  '.##.##.##.###..#.#.##.##..###',
  '..#..###...#.###.#.#.##..#..#',
  '#..........##.#....#.#.##....',
  '##..#.##..#.####..##..##.#..#',
  '...#.#..##...###.#.##.##.####',
  '####..####.....#...#........#',
  '..##.#....####.##.#.#.###....',
  '####.##..#.###..#..#######.#.',
  '........###.#..#..#.#...###.#',
  '#######.#...####..#.#.#.#...#',
  '#.....#..#....###.###...##..#',
  '#.###.#...#.####...######..##',
  '#.###.#..###.#####......#...#',
  '#.###.#.#.###..#.##.##..#..##',
  '#.....#....##..##..####..#...',
  '#######.####.#..#...##.##...#',
];
const MARGIN = 4;

/** Pixels of a `width` × `height` picture with the code filling it (`blank`: a white picture). */
export function qrPixels(width: number, height: number, blank = false) {
  const data = new Uint8ClampedArray(width * height * 4).fill(255);
  const size = MODULES.length + 2 * MARGIN;
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const row = MODULES[Math.floor((y * size) / height) - MARGIN];
    if (!blank && row?.[Math.floor((x * size) / width) - MARGIN] === '#') data.fill(0, (y * width + x) * 4, (y * width + x) * 4 + 3);
  }
  return { data, width, height, colorSpace: 'srgb' } as ImageData;
}

/** jsdom has no canvas: every canvas reads back the code (or `blank`), at the size it was given. Returns the sizes that were
 *  read. Undone by `vi.restoreAllMocks()`. */
export function stubCanvas(opts: { blank?: boolean } = {}) {
  const sizes: number[][] = [];
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    drawImage: () => {},
    getImageData: (_x: number, _y: number, w: number, h: number) => { sizes.push([w, h]); return qrPixels(w, h, opts.blank); },
  } as unknown as CanvasRenderingContext2D);
  return sizes;
}
