const newsForm = $("#newsForm");
let lastNews;

async function loadNews() {
  const status = $("#newsLibraryStatus"), list = $("#newsLibraryList");
  try {
    const posts = await api("/api/news");
    list.replaceChildren(...posts.map((post) => {
      const card = document.createElement("article"); card.className = "media-entry";
      const title = document.createElement("h3"); title.textContent = post.title;
      const open = document.createElement("button"); open.type = "button"; open.className = "sek mini"; open.textContent = "Öffnen";
      open.onclick = async () => { lastNews = await api(`/api/news/${post.id}`); showNews(lastNews); };
      card.append(title, open); return card;
    }));
    status.textContent = posts.length ? "" : "Noch keine Beiträge gespeichert.";
  } catch (error) { status.textContent = error.message; }
}
function showNews(post) {
  $("#newsResultTitle").textContent = post.title;
  $("#newsResultExcerpt").textContent = post.excerpt;
  $("#newsResult").hidden = false;
}
newsForm.onsubmit = async (event) => {
  event.preventDefault(); const button = $("#generateNews"); button.disabled = true;
  $("#newsStatus").textContent = "Lokaler Beitrag wird erstellt …";
  try { lastNews = await api("/api/news/generate", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(newsForm))) }); showNews(lastNews); $("#newsStatus").textContent = "Beitrag gespeichert."; loadNews(); }
  catch (error) { $("#newsStatus").textContent = error.message; } finally { button.disabled = false; }
};
$("#copyNewsContent").onclick = async () => { if (lastNews) await navigator.clipboard.writeText(lastNews.content); };
$("#libraryNewsTab").onclick = loadNews;
