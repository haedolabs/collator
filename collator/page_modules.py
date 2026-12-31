"""Add-ons this engine can use, described without loading their code."""
from . import addons


def modules():
    rows = []
    for addon in addons.usable():
        manifest = addon.manifest
        commands = [{"name": prefix + name, "help": help_text}
                    for key, prefix in (("commands", ""), ("media_commands", "media "))
                    for name, help_text in addon.get(key).items()]
        rows.append({"id": addon.id, "title": manifest["name"], "version": manifest["version"],
                     "description": manifest.get("description", ""), "commands": commands,
                     "requires": sorted(addon.get("addons"))})
    return rows


SCRIPT = r"""
function appendModules(box, modules, id) {
  const rows = (modules || []).filter(m => !id || m.id === id);
  if (id && !rows.length) box.append(el("p", "muted", "This add-on is unavailable in this workspace’s engine."));
  if (!rows.length) return;
  box.append(el("h2", "", "Add-ons"), el("p", "muted", "Add-ons belong to the engine. Packages are installed separately for each workspace."));
  for (const m of rows) {
    const card = el("div", "item");
    card.append(el("h3", "", m.title), el("span", "muted", "Version " + m.version));
    if (m.description) card.append(el("p", "", m.description));
    if (m.requires.length) card.append(el("p", "muted", "Requires " + m.requires.join(", ")));
    if (m.commands.length) {
      card.append(el("h4", "", "Terminal commands"), el("p", "muted", "Run these examples in Terminal to see each command’s options."));
      for (const c of m.commands) {
        if (!/^(?:media )?[a-z][a-z0-9-]*$/.test(c.name)) continue;
        card.append(el("code", "", "collator " + c.name + " --help"), el("p", "", c.help));
      }
    } else card.append(el("p", "muted", "This add-on has no Terminal commands of its own."));
    box.append(card);
  }
}
"""
