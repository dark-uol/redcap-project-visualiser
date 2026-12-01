/* Helpers for tests that drive the store. Loading a project and building its view are asynchronous (they go through the project
   service), so a test waits for them instead of reading the store straight after a write. */
import { flush } from 'solid-js';

/** The part of the store these helpers read. */
interface SettlingStore {
  catalogue: () => unknown;
  loading: () => boolean;
  currentView: () => unknown;
}

/**
 * Settles Solid's batched updates and waits until the project is loaded and the view for the current filter has arrived
 * (immediately when nothing is loaded and nothing is loading). Throws if that does not happen.
 */
export async function untilSettled(store: SettlingStore, maxTurns = 400): Promise<void> {
  for (let turn = 0; turn < maxTurns; turn++) {
    flush();
    if (!store.loading() && (store.catalogue() === null || store.currentView() !== null)) return;
    await new Promise<void>((resolve) => { setTimeout(resolve, 0); });
  }
  throw new Error('the store did not settle: the project is still loading or the view never arrived');
}

/** Waits for the next turn of the event loop, then lets Solid settle: for asserting that something has NOT happened. */
export async function turn(): Promise<void> {
  await new Promise<void>((resolve) => { setTimeout(resolve, 0); });
  flush();
}

/** Waits until the service has answered about `id` under the current filter (reading it is what asks), as the explore buttons need before they work. */
export async function untilNodeReply(store: { nodeReply: (id: string) => unknown }, id: string, maxTurns = 400): Promise<void> {
  for (let turnCount = 0; turnCount < maxTurns; turnCount++) {
    flush();
    if (store.nodeReply(id)) return;
    await new Promise<void>((resolve) => { setTimeout(resolve, 0); });
  }
  throw new Error('the service never answered about ' + id);
}
