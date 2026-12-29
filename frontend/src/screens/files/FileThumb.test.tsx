import { afterEach, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { FileThumb } from './FileDetailPanel';
import { setApiKey, clearApiKey } from '../../auth/apiKeyStore';
import type { LibraryFile } from '../../data/types';

afterEach(() => clearApiKey());

it('asks for the thumbnail with the API key, which an <img> cannot send as a header', () => {
  setApiKey('k1');
  render(<FileThumb file={{ id: 1, original_filename: 'a.stl', thumbnail_url: '/api/v1/files/1/thumbnails/view-1.png', plate_count: 1 } as LibraryFile} />);
  expect(screen.getByRole('img').getAttribute('src')).toBe('/api/v1/files/1/thumbnails/view-1.png?key=k1');
});
