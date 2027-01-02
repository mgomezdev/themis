import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ConnectionFields } from './ConnectionFields';
import { IP_FIELD } from '../test/printerTypes';

const FIELDS = [IP_FIELD,
  { ...IP_FIELD, name: 'access_code', label: 'Access Code', field_type: 'password' as const, required: true, placeholder: '' },
  { ...IP_FIELD, name: 'api_key', label: 'API key', field_type: 'password' as const, required: false, placeholder: '' }];

let value: Record<string, string>;
function Form({ secretsSet }: { secretsSet: string[] }) {
  const [v, setV] = useState<Record<string, string>>({ ip_address: '10.0.0.4' });
  value = v;
  return <ConnectionFields fields={FIELDS} value={v} secretsSet={secretsSet} onChange={setV} />;
}

describe('ConnectionFields', () => {
  it('says a credential is saved, and leaves an untouched or emptied one out of the value (which keeps it)', async () => {
    const user = userEvent.setup();
    render(<Form secretsSet={['access_code']} />);
    const code = screen.getByLabelText(/Access Code/);
    expect(code).toHaveAttribute('type', 'password');
    expect(code).toHaveAttribute('placeholder', expect.stringMatching(/^Saved/));
    expect(value).toEqual({ ip_address: '10.0.0.4' });

    await user.type(code, 'NEW');
    expect(value.access_code).toBe('NEW');
    await user.clear(code);
    expect(value).not.toHaveProperty('access_code');
  });

  it('removes a saved optional credential only when asked to, and can take that back', async () => {
    const user = userEvent.setup();
    render(<Form secretsSet={['access_code', 'api_key']} />);
    expect(screen.queryByRole('button', { name: 'Remove saved Access Code' })).toBeNull();      // required: can't be removed

    await user.click(screen.getByRole('button', { name: 'Remove saved API key' }));
    expect(value.api_key).toBe('');                                                             // "" clears it on the server
    await user.click(screen.getByRole('button', { name: 'Keep saved API key' }));
    expect(value).not.toHaveProperty('api_key');
  });

  it('a credential that is not saved shows neither', () => {
    render(<Form secretsSet={[]} />);
    expect(screen.getByLabelText(/API key/)).not.toHaveAttribute('placeholder', expect.stringMatching(/Saved/));
    expect(screen.queryByRole('button')).toBeNull();
  });
});
