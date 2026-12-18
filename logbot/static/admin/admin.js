/* Админка vetka (LOG-63): подсказки графиков, нажатие на строку таблицы, кнопка «Скопировать», края меню; LOG-74 —
   раскрытие источника в таблице ссылок. Без этого
   файла всё работает: данные графика есть в таблице под ним, в строке есть обычная ссылка. Запросов не делает. */
(function () {
  "use strict";

  function chart(box) {
    var hits = Array.prototype.slice.call(box.querySelectorAll(".hit"));
    var tip = box.querySelector(".tip-box");
    var at = -1;
    if (!hits.length || !tip) return;

    function show(i) {
      if (at >= 0) hits[at].classList.remove("on");
      at = Math.max(0, Math.min(hits.length - 1, i));
      var hit = hits[at];
      hit.classList.add("on");
      tip.textContent = "";
      var value = document.createElement("b");
      value.textContent = hit.dataset.v;
      var name = document.createElement("span");
      name.textContent = hit.dataset.t;
      tip.append(value, name);
      tip.hidden = false;
      var field = box.getBoundingClientRect(), mark = hit.getBoundingClientRect();
      var left = mark.left + mark.width / 2 - field.left - tip.offsetWidth / 2;
      tip.style.left = Math.max(0, Math.min(field.width - tip.offsetWidth, left)) + "px";
    }
    function hide() {
      if (at >= 0) hits[at].classList.remove("on");
      at = -1;
      tip.hidden = true;
    }
    hits.forEach(function (hit, i) {
      hit.addEventListener("pointerenter", function () { show(i); });
      hit.addEventListener("click", function () { show(i); });
    });
    box.addEventListener("pointerleave", function () { if (document.activeElement !== box) hide(); });
    box.addEventListener("focus", function () { if (at < 0 && box.matches(":focus-visible")) show(hits.length - 1); });
    box.addEventListener("blur", hide);
    box.addEventListener("keydown", function (ev) {
      var to = { ArrowLeft: at - 1, ArrowRight: at + 1, Home: 0, End: hits.length - 1 }[ev.key];
      if (ev.key === "Escape") { hide(); return; }
      if (to === undefined) return;
      ev.preventDefault();
      show(at < 0 ? hits.length - 1 : to);
    });
  }

  function rows() {
    document.addEventListener("click", function (ev) {
      var row = ev.target.closest("tr[data-href]");
      if (!row || ev.target.closest("a, button, input, summary, label") || String(window.getSelection())) return;
      if (ev.metaKey || ev.ctrlKey) window.open(row.dataset.href, "_blank", "noopener");
      else window.location.href = row.dataset.href;
    });
  }

  function copy() {
    document.querySelectorAll("button[data-copy]").forEach(function (b) {
      if (!navigator.clipboard) return;
      b.hidden = false;
      b.addEventListener("click", function () {
        navigator.clipboard.writeText(b.dataset.copy).then(function () {
          var was = b.textContent;
          b.textContent = b.dataset.done;
          setTimeout(function () { b.textContent = was; }, 1500);
        });
      });
    });
  }

  /* раскрытая подсказка «?» закрывается по Esc и нажатию мимо; за край экрана не выходит: сдвигается внутрь */
  function tips() {
    document.addEventListener("toggle", function (ev) {
      var d = ev.target;
      if (!d.matches || !d.matches("details.tip") || !d.open) return;
      var text = d.querySelector(".tip-text"), wide = document.documentElement.clientWidth;
      text.style.translate = "";
      var box = text.getBoundingClientRect();
      var by = Math.max(16 - box.left, Math.min(0, wide - 16 - box.right));
      if (by) text.style.translate = Math.round(by) + "px 0";
    }, true);
    document.addEventListener("click", function (ev) {
      document.querySelectorAll("details.tip[open]").forEach(function (d) { if (!d.contains(ev.target)) d.open = false; });
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key !== "Escape") return;
      document.querySelectorAll("details.tip[open]").forEach(function (d) { d.open = false; d.firstElementChild.focus(); });
    });
  }

  /* меню выше окна: открытый раздел виден сразу, края показывают, что есть ещё пункты */
  function menu() {
    var nav = document.querySelector("#menu nav");
    if (!nav) return;

    function edges() {
      nav.classList.toggle("more-up", nav.scrollTop > 1);
      nav.classList.toggle("more-down", nav.scrollHeight - nav.clientHeight - nav.scrollTop > 1);
    }
    function reveal() {
      var here = nav.querySelector("[aria-current]");
      if (here) {
        var box = nav.getBoundingClientRect(), item = here.getBoundingClientRect();
        if (item.top < box.top || item.bottom > box.bottom - 40) {
          nav.scrollTop += item.top - box.top - (nav.clientHeight - item.height) / 2;
        }
      }
      edges();
    }
    nav.addEventListener("scroll", edges, { passive: true });
    window.addEventListener("resize", edges);
    document.getElementById("menu").addEventListener("show.bs.offcanvas", reveal);
    reveal();
  }

  /* LOG-74: строка источника в таблице ссылок раскрывает его размещения; без скрипта размещения видны сразу */
  function folds() {
    document.querySelectorAll("button.link-toggle").forEach(function (b) {
      var rows = document.getElementById(b.getAttribute("aria-controls"));
      if (!rows) return;
      function set(open) {
        b.setAttribute("aria-expanded", open ? "true" : "false");
        rows.hidden = !open;
      }
      b.hidden = false;
      set(false);
      b.addEventListener("click", function () { set(b.getAttribute("aria-expanded") !== "true"); });
    });
  }

  document.querySelectorAll(".chart").forEach(chart);
  menu();
  rows();
  copy();
  tips();
  folds();
})();
