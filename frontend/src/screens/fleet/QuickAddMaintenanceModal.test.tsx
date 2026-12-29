import { afterEach, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QuickAddMaintenanceModal } from './QuickAddMaintenanceModal';
import { apiPrinter } from '../../test/apiFixtures';
import { stubFetch } from '../../test/fetchStub';
import { thumbSrcs } from '../../test/printerThumbs';
import type { Printer } from '../../data/types';

afterEach(() => { vi.unstubAllGlobals(); });

it('names and pictures the printer the item is for', async () => {
  stubFetch({ 'GET /api/v1/printers/7': apiPrinter({}), 'GET /api/v1/printers/orca-machine-catalog': [] });
  render(<QuickAddMaintenanceModal printer={{ id: '7', nickname: 'Lava' } as Printer} fleetModels={[]} onClose={() => {}} onSaved={() => {}} />);
  expect(await screen.findByText('Lava')).toBeTruthy();
  expect(thumbSrcs()).toEqual(['/api/v1/printers/7/image']);
});
