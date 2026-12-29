import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { resetPluginStore } from '../api/plugins';
import { Reply, stubFetch } from '../test/fetchStub';
import { inventoryRoutes, mkPlugin, mkSpool } from '../test/inventoryFixtures';
import { stubNfc } from '../test/nfcFake';
import { ScanTagButton } from './ScanTagButton';

const SPOOLS = [mkSpool('11', { material: { name: 'Red' } }), mkSpool('12', { material: { name: 'Sky blue' }, location: 'Shelf B' })];
const TAG = '04:a1:b2:c3:d4:e5:f6', UID = '04A1B2C3D4E5F6';
const RESOLVE = 'POST /api/v1/inventory/tags/resolve';

async function open(over: Record<string, unknown> = {}, nfc = stubNfc()) {
  const api = stubFetch({ ...inventoryRoutes({ spools: SPOOLS, plugin: mkPlugin({ id: 'p', capabilities: ['TAG_LINKS'] }) }), ...over });
  const onSpool = vi.fn();
  render(<ScanTagButton label="Scan tag" onSpool={onSpool} />);
  await userEvent.click(await screen.findByRole('button', { name: 'Scan tag' }));
  return { api, onSpool, nfc };
}

describe('ScanTagButton', () => {
  afterEach(() => { vi.unstubAllGlobals(); resetPluginStore(); });

  it('a linked tag picks its spool, closes the dialog and releases the reader', async () => {
    const { api, onSpool, nfc } = await open({ [RESOLVE]: { uid: UID, spool_ref: '12' } });
    expect(nfc.listening()).toBe(1);
    await nfc.tap(TAG);
    await waitFor(() => expect(onSpool).toHaveBeenCalledWith(SPOOLS[1]));
    expect(api.to('POST', '/api/v1/inventory/tags/resolve').map(c => c.body)).toEqual([{ uid: TAG }]);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(nfc.listening()).toBe(0);
  });

  it('a new tag is linked to the spool chosen from the list, then that spool is picked', async () => {
    const { api, onSpool, nfc } = await open({
      [RESOLVE]: { uid: UID, spool_ref: null }, 'POST /api/v1/inventory/spools/12/tags': { uid: UID, spool_ref: '12' } });
    await nfc.tap(TAG);
    expect((await screen.findByText(/isn’t linked to a spool yet/)).textContent).toContain(UID);
    await userEvent.type(screen.getByLabelText('Search spools'), 'shelf b');
    expect(screen.queryByRole('button', { name: /#11/ })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: /#12 Sky blue/ }));
    expect(onSpool).not.toHaveBeenCalled();                    // choosing alone links nothing
    expect(api.to('POST', '/api/v1/inventory/spools/12/tags')).toHaveLength(0);
    await userEvent.click(screen.getByRole('button', { name: 'Link tag to #12 and use it' }));
    await waitFor(() => expect(onSpool).toHaveBeenCalledWith(SPOOLS[1]));
    expect(api.to('POST', '/api/v1/inventory/spools/12/tags').map(c => c.body)).toEqual([{ uid: UID }]);
  });

  it('keeps the choice and picks nothing when the link cannot be saved', async () => {
    const { onSpool, nfc } = await open({
      [RESOLVE]: { uid: UID, spool_ref: null }, 'POST /api/v1/inventory/spools/11/tags': new Reply(503, { detail: 'offline' }) });
    await nfc.tap(TAG);
    await userEvent.click(await screen.findByRole('button', { name: /#11 Red/ }));
    await userEvent.click(screen.getByRole('button', { name: /Link tag to #11/ }));
    expect((await screen.findByRole('alert')).textContent).toBe('Could not link the tag: offline');
    expect(onSpool).not.toHaveBeenCalled();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: /Link tag to #11/ }).disabled).toBe(false);
  });

  it('a tag held to the phone is looked up once; after a failed lookup the same tag tries again', async () => {
    let fail = true;
    const { api, onSpool, nfc } = await open({ [RESOLVE]: () => fail ? new Reply(503, { detail: 'offline' }) : { uid: UID, spool_ref: null } });
    await nfc.tap(TAG);
    expect((await screen.findByRole('alert')).textContent).toContain('offline');
    fail = false;
    await nfc.tap(TAG);
    await screen.findByText(/isn’t linked/);
    await nfc.tap(TAG);
    expect(api.to('POST', '/api/v1/inventory/tags/resolve')).toHaveLength(2);
    expect(onSpool).not.toHaveBeenCalled();
  });

  it('when a second tag is held up before the first is answered, only the second counts', async () => {
    const answers: ((v: unknown) => void)[] = [];
    const { onSpool, nfc } = await open({ [RESOLVE]: () => new Promise(r => { answers.push(r); }) });
    await nfc.tap(TAG);
    await nfc.tap('aa:bb:cc:dd');
    await waitFor(() => expect(answers).toHaveLength(2));
    answers[0]!({ uid: UID, spool_ref: '11' });
    await new Promise(r => setTimeout(r, 20));
    expect(onSpool).not.toHaveBeenCalled();
    answers[1]!({ uid: 'AABBCCDD', spool_ref: '12' });
    await waitFor(() => expect(onSpool).toHaveBeenCalledTimes(1));
    expect(onSpool.mock.calls).toEqual([[SPOOLS[1]]]);
  });

  it('an answer after the dialog was closed picks nothing', async () => {
    let answer: (v: unknown) => void = () => {};
    const { onSpool, nfc } = await open({ [RESOLVE]: () => new Promise(r => { answer = r; }) });
    await nfc.tap(TAG);
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    answer({ uid: UID, spool_ref: '12' });
    await new Promise(r => setTimeout(r));
    expect(onSpool).not.toHaveBeenCalled();
  });

  /** Opens the dialog on a new tag and starts linking it to #11; the link route answers when `finish` is called. */
  async function linking(resolve: unknown = { uid: UID, spool_ref: null }) {
    let finish: () => void = () => {};
    const r = await open({ [RESOLVE]: resolve,
      'POST /api/v1/inventory/spools/11/tags': () => new Promise(done => { finish = () => done({ uid: UID, spool_ref: '11' }); }) });
    await r.nfc.tap(TAG);
    await userEvent.click(await screen.findByRole('button', { name: /#11 Red/ }));
    await userEvent.click(screen.getByRole('button', { name: /Link tag to #11/ }));
    return { ...r, finish: () => { finish(); } };
  }

  it('while a link is being saved another tag and a second press are ignored, and the button keeps the focus', async () => {
    const { api, onSpool, nfc, finish } = await linking();
    const button = screen.getByRole('button', { name: 'Linking…' });
    expect(document.activeElement).toBe(button);
    await userEvent.click(button);
    await nfc.tap('aa:bb:cc:dd');
    expect(api.to('POST', '/api/v1/inventory/tags/resolve')).toHaveLength(1);
    expect(api.to('POST', '/api/v1/inventory/spools/11/tags')).toHaveLength(1);
    finish();
    await waitFor(() => expect(onSpool.mock.calls).toEqual([[SPOOLS[0]]]));
  });

  it('closing the dialog while a link is being saved picks nothing', async () => {
    const { onSpool, finish } = await linking();
    await userEvent.keyboard('{Escape}');
    finish();
    await new Promise(r => setTimeout(r, 20));
    expect(onSpool).not.toHaveBeenCalled();
  });

  it('a linked tag whose spool is missing from the list is not offered for linking, and can be held up again', async () => {
    const { api, onSpool, nfc } = await open({ [RESOLVE]: { uid: UID, spool_ref: '99' } });
    await nfc.tap(TAG);
    expect((await screen.findByRole('alert')).textContent).toContain('on spool #99');
    expect(screen.queryByLabelText('Search spools')).toBeNull();
    expect(onSpool).not.toHaveBeenCalled();
    await nfc.tap(TAG);
    await waitFor(() => expect(api.to('POST', '/api/v1/inventory/tags/resolve')).toHaveLength(2));
  });

  it('uses the handler of the latest render, and leaves the focus where that handler puts it', async () => {
    let answer: (v: unknown) => void = () => {};
    stubFetch({ ...inventoryRoutes({ spools: SPOOLS, plugin: mkPlugin({ id: 'p', capabilities: ['TAG_LINKS'] }) }),
      [RESOLVE]: () => new Promise(r => { answer = r; }) });
    const nfc = stubNfc();
    const old = vi.fn(), latest = vi.fn(() => screen.getByLabelText('Next').focus());
    const ui = (onSpool: () => void) => <><ScanTagButton label="Scan tag" onSpool={onSpool} /><input aria-label="Next" /></>;
    const { rerender } = render(ui(old));
    await userEvent.click(await screen.findByRole('button', { name: 'Scan tag' }));
    await nfc.tap(TAG);
    rerender(ui(latest));
    answer({ uid: UID, spool_ref: '12' });
    await waitFor(() => expect(latest).toHaveBeenCalledTimes(1));
    expect(old).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(document.activeElement).toBe(screen.getByLabelText('Next'));
  });

  it('explains a tag the browser cannot read', async () => {
    const { nfc } = await open();
    await nfc.tapUnreadable();
    expect(screen.getByRole('alert').textContent).toMatch(/can’t read this tag/);
  });

  it('explains a refused permission', async () => {
    await open({}, stubNfc({ name: 'NotAllowedError' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/not allowed/);
  });

  it('is not offered without an NFC reader, nor when the inventory cannot link tags', async () => {
    const routes = inventoryRoutes({ plugin: mkPlugin({ id: 'p', capabilities: ['TAG_LINKS'] }) });
    stubFetch(routes);
    const { unmount } = render(<ScanTagButton label="Scan tag" onSpool={() => {}} />);
    expect(screen.queryByRole('button')).toBeNull();
    unmount();

    stubNfc();
    const api = stubFetch({ ...routes, ...inventoryRoutes({ plugin: mkPlugin({ id: 'p', capabilities: ['LABEL_SCAN'] }) }) });
    render(<ScanTagButton label="Scan tag" onSpool={() => {}} />);
    await waitFor(() => expect(api.to('GET', '/api/v1/plugins')).toHaveLength(1));
    await new Promise(r => setTimeout(r));
    expect(screen.queryByRole('button')).toBeNull();
  });
});
