// Current API keys and older responses from hubs without an identity registry.
export const stopReference = (stop) => stop.stop_key || stop.id || stop.stop_id;

export async function restoreFilters(stop, params, api) {
  const filters = {};
  for (const [field, values] of [["line", stop.lines], ["direction", stop.directions]]) {
    const value = params.get(field);
    if (!value) continue;
    if (!values.includes(value))
      throw new Error("Uložená linka nebo směr již není v nabídce. Vyberte prosím zastávku a filtry znovu.");
    filters[field] = value;
  }
  let platform = params.get("platform");
  if (platform) {
    // Even an exact current raw ID might have been recycled. Let the server check history.
    if (!stop.platforms.some((p) => p.stop_key === platform))
      platform = stopReference(await api(`stops/${encodeURIComponent(platform)}`));
    if (!stop.platforms.some((p) => stopReference(p) === platform))
      throw new Error("Stanoviště nepatří k vybrané zastávce. Vyberte prosím zastávku a stanoviště znovu.");
    filters.platform = platform;
  }
  return filters;
}
