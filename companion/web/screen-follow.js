// A controller is scoped to its avatar, never its session-specific BG3 user
// number. A portrait pin is a temporary inspection, separate from the player
// this browser follows when the pin is released.
const guid = /^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i;
export const avatarKey = value => guid.test(value || "") ? value.toLowerCase() : "";

function stored(store, key) {
  try { return avatarKey(globalThis[store]?.getItem(key)); }
  catch { return ""; } // private browsing can deny access
}

function remember(store, key, value) {
  try {
    if (value) globalThis[store]?.setItem(key, value);
    else globalThis[store]?.removeItem(key);
  } catch { /* The URL still carries this window's choice. */ }
}

export class ScreenFollow {
  constructor() {
    this.key = "";
    this.player = "";
    this.groups = [];
    this.anchor = null;
    this.explicit = false;
    this.matched = false;
  }

  update(frame, campaign, live) {
    const key = campaign ? "camp-atlas-player:" + campaign : "";
    if (this.key !== key) {
      this.key = key;
      this.campaign = campaign;
      this.player = key && (stored("sessionStorage", key) || stored("localStorage", key));
      this.explicit = this.matched = false;
    }
    this.groups = live && Array.isArray(frame?.players) && frame.players.length > 1 ? frame.players : [];
    const choice = this.groups.find(g => g.id === this.player);
    const firstMatch = choice && !this.matched;
    if (choice) this.matched = true;
    // Never reassign a missing player to somebody else's controller. Keep
    // their avatar during brief gaps, a load, or a controller reconnect.
    this.anchor = choice || ((this.explicit || this.matched) && this.player &&
      frame?.party?.some(m => m.id === this.player) ? {id:this.player,activeId:this.player} : null);
    if (firstMatch && this.key && !this.explicit) {
      remember("sessionStorage", this.key, this.player);
    }
  }

  choose(id, frame) {
    const value = avatarKey(id);
    if (id && (!value || (this.split && !this.groups.some(group => group.id === value)))) return false;
    if (value && !frame?.party?.some(m => m.id === value)) return false;
    this.player = value;
    this.explicit = Boolean(value);
    this.matched = false;
    if (this.key) {
      remember("sessionStorage", this.key, value);
      remember("localStorage", this.key, value);
    }
    this.update(frame, this.campaign, this.groups.length > 0);
    return true;
  }

  get split() { return this.groups.length > 1; }

  leaderOf(id) {
    return this.groups.find(g => g.members.includes(id))?.id;
  }

  // Keep the whole party visible. Lead with this player's avatar, then the
  // rest of their group. Roster and rail still use the game's owner links.
  ordered(party) {
    if (!this.split) return party;
    const rank = new Map();
    for (const [index,group] of this.groups.entries()) {
      const base = group.id === this.player ? 0 : (index + 1) * 2;
      for (const member of group.members) rank.set(member, base + Number(member !== group.id));
    }
    const last = 2 * (this.groups.length + 1);
    return [...party].sort((a,b) => (rank.get(a.id) ?? last) - (rank.get(b.id) ?? last));
  }

  target(frame) {
    const id = this.anchor?.id;
    if (!id) return null;
    const actor = this.anchor.activeId;
    const valid = actor && (actor === id || this.anchor.members?.includes(actor));
    return (valid && frame.party.find(m => m.id === actor)) || frame.party.find(m => m.id === id);
  }
}
