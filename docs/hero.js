// Shows one of the screens in songs.js at the top of the project page. Starts
// anywhere, then moves on one per visit, so none repeats until all have shown.
// During a login the project page is hidden, so this does nothing.
if (!document.getElementById("intro").hidden) {
  let index = Math.floor(Math.random() * SONGS.length);
  try {
    const last = Number.parseInt(localStorage.getItem("song"), 10);
    if (last >= 0) index = (last + 1) % SONGS.length;
    localStorage.setItem("song", index);
  } catch {
    // Storage is blocked, so a random song it is.
  }
  const hero = document.getElementById("hero");
  hero.alt = SONGS[index].alt;
  hero.src = SONGS[index].src;
}
