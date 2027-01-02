/* Public demo Creative Studio. The page is isolated from the local creative queue. */
(function () {
  "use strict";

  var AVOID_KEY = "bb.creative.avoid";
  // Words drawn into the advert follow the language of the creative, not the language of the interface.
  var BAKED = {
    de: {
      ai: "KI-generiertes Bild, Workers AI flux-1-schnell", template: "Vorlagenzeichnung (nicht KI-generiert)",
      person: "Illustratives KI-Bild, keine echte Person", animated: "Animierte Anzeige, kein KI-Video",
      chat: "Chat-Story", colleague: "Kollegium", lead: "Teamleitung", card: "Karte {n} von 3",
      fiction: "Fiktive Szene", perDish: "pro Gericht", toPrice: "bis"
    },
    en: {
      ai: "AI-generated image, Workers AI flux-1-schnell", template: "Template drawing (not AI-generated)",
      person: "Illustrative AI image, not a real person", animated: "Animated creative, not AI video",
      chat: "Chat story", colleague: "Colleague", lead: "Team lead", card: "Card {n} of 3",
      fiction: "Fictional scene", perDish: "per dish", toPrice: "to"
    }
  };
  var FORMAT_NAMES = { square: "Square", portrait: "Portrait", landscape: "Landscape", carousel: "Carousel", video: "Short video" };
  var FIELD_NAMES = {
    angle_title: "Angle", insight: "Insight", scenario: "Scenario", hook: "Hook", headline: "Headline",
    supporting_copy: "Supporting copy", cta: "Call to action", visual_direction: "Visual direction"
  };

  function request(path, payload) {
    return fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Accept": "application/json", "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    }).catch(function () {
      throw new Error(window.tr("The application does not answer. Check that it is running."));
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) {
        if (!response.ok) {
          var error = new Error(typeof body.detail === "string" ? window.tr(body.detail) : window.tr("The request could not be completed."));
          error.status = response.status;
          error.reason = body.reason || "";
          error.problems = body.problems || [];
          throw error;
        }
        return body;
      });
    });
  }

  function readAvoid() {
    try {
      var parsed = JSON.parse(window.sessionStorage.getItem(AVOID_KEY) || "[]");
      return Array.isArray(parsed) ? parsed.filter(function (item) { return typeof item === "string"; }).slice(-36) : [];
    } catch (error) {
      return [];
    }
  }

  function saveAvoid(items) {
    try {
      window.sessionStorage.setItem(AVOID_KEY, JSON.stringify(items.slice(-36)));
    } catch (error) {
      // The current page still keeps the list in memory when browser storage is unavailable.
    }
  }

  function loadImage(src) {
    return new Promise(function (resolve, reject) {
      var image = new Image();
      image.onload = function () { resolve(image); };
      image.onerror = function () { reject(new Error(window.tr("The generated image could not be loaded."))); };
      image.src = src;
    });
  }

  function canvasSize(format) {
    return {
      square: [1080, 1080],
      portrait: [1080, 1350],
      landscape: [1200, 628],
      carousel: [1080, 1080],
      video: [1080, 1350]
    }[format] || [1080, 1080];
  }

  function coverImage(ctx, image, width, height, progress) {
    var zoom = 1 + (progress || 0) * .075;
    var fit = Math.max(width / image.width, height / image.height) * zoom;
    var sourceWidth = width / fit, sourceHeight = height / fit;
    var sourceX = Math.max(0, (image.width - sourceWidth) / 2 + (progress || 0) * image.width * .025);
    var sourceY = Math.max(0, (image.height - sourceHeight) / 2 - (progress || 0) * image.height * .025);
    ctx.drawImage(image, sourceX, sourceY, sourceWidth, sourceHeight, 0, 0, width, height);
  }

  function openCreativeDatabase() {
    return new Promise(function (resolve, reject) {
      if (!window.indexedDB) {
        reject(new Error(window.tr("Browser storage is unavailable.")));
        return;
      }
      var opening = window.indexedDB.open("bella-bona-creative-library", 1);
      opening.onupgradeneeded = function () {
        if (!opening.result.objectStoreNames.contains("creatives")) {
          opening.result.createObjectStore("creatives", { keyPath: "id" });
        }
      };
      opening.onsuccess = function () { resolve(opening.result); };
      opening.onerror = function () { reject(new Error(window.tr("The browser library could not be opened."))); };
      opening.onblocked = function () { reject(new Error(window.tr("Close another Creative Studio tab to use the browser library."))); };
    });
  }

  function readCreatives() {
    return openCreativeDatabase().then(function (database) {
      return new Promise(function (resolve, reject) {
        var transaction = database.transaction("creatives", "readonly");
        var reading = transaction.objectStore("creatives").getAll();
        var records = [];
        reading.onsuccess = function () { records = reading.result || []; };
        reading.onerror = function () { reject(new Error(window.tr("The browser library could not be read."))); };
        transaction.oncomplete = function () {
          database.close();
          resolve(records.sort(function (a, b) { return b.createdAt - a.createdAt; }));
        };
        transaction.onerror = function () { database.close(); reject(new Error(window.tr("The browser library could not be read."))); };
        transaction.onabort = function () { database.close(); reject(new Error(window.tr("The browser library could not be read."))); };
      });
    });
  }

  function saveCreativeRecord(record) {
    return openCreativeDatabase().then(function (database) {
      return new Promise(function (resolve, reject) {
        var transaction = database.transaction("creatives", "readwrite");
        var store = transaction.objectStore("creatives");
        var reading = store.getAll();
        reading.onsuccess = function () {
          var records = (reading.result || []).sort(function (a, b) { return a.createdAt - b.createdAt; });
          records.slice(0, Math.max(0, records.length + 1 - 30)).forEach(function (oldest) { store.delete(oldest.id); });
          store.put(record);
        };
        reading.onerror = function () { transaction.abort(); };
        transaction.oncomplete = function () { database.close(); resolve(); };
        transaction.onerror = function () { database.close(); reject(new Error(window.tr("The advert could not be saved in the browser library."))); };
        transaction.onabort = function () { database.close(); reject(new Error(window.tr("The advert could not be saved in the browser library."))); };
      });
    });
  }

  function deleteCreativeRecord(id) {
    return openCreativeDatabase().then(function (database) {
      return new Promise(function (resolve, reject) {
        var transaction = database.transaction("creatives", "readwrite");
        transaction.objectStore("creatives").delete(id);
        transaction.oncomplete = function () { database.close(); resolve(); };
        transaction.onerror = function () { database.close(); reject(new Error(window.tr("The saved advert could not be removed."))); };
        transaction.onabort = function () { database.close(); reject(new Error(window.tr("The saved advert could not be removed."))); };
      });
    });
  }

  function downloadBlob(blob, name) {
    var url = URL.createObjectURL(blob);
    var anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = name;
    anchor.click();
    window.setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  document.addEventListener("alpine:init", function () {
    Alpine.data("creativeStudio", function () {
      return {
        mode: "generate",
        persona: "",
        city: "",
        objective: "enquiries",
        format: "portrait",
        language: document.documentElement.lang === "de" ? "de" : "en",
        angle: "",
        customAngle: "",
        style: "editorial_food",
        layout: "",
        avoid: readAvoid(),
        brief: null,
        // What the brief was made from: angle, persona, city, offer fact and the request itself. The advert is drawn
        // from this, so changing a control never changes an advert that is already there.
        basis: null,
        briefLanguage: "en",
        source: "",
        left: null,
        imagesLeft: null,
        offerTemplate: false,
        image: null,
        imageSource: "",
        imageShowsPeople: false,
        imageModel: "",
        imageLabel: "",
        imageError: "",
        imageBusy: false,
        canvasReady: false,
        canRecord: Boolean(window.bbCreativeVideoType && window.bbCreativeVideoType()),
        keepImage: false,
        saving: false,
        libraryOpen: false,
        libraryError: "",
        savedCreatives: [],
        libraryUrls: [],
        variationsOpen: false,
        variations: [],
        carouselCards: [{ index: 0 }, { index: 1 }, { index: 2 }],
        chatStoryActive: false,
        videoBusy: false,
        busy: false,
        error: "",
        status: "",

        tr: function (text, values) { return window.tr(text, values); },

        // In a click handler $el is the button, so the studio is looked up from there.
        root: function () { return this.$el.closest(".creative-studio"); },

        baked: function (key) { return (BAKED[this.briefLanguage] || BAKED.en)[key]; },

        formatName: function (format) { return window.tr(FORMAT_NAMES[format] || format); },

        description: function () {
          return this.brief ? this.brief.headline + ". " + this.brief.supporting_copy + " " + this.brief.cta : "";
        },

        cardCopy: function (index) {
          if (!this.brief) return { headline: "", supporting: "" };
          return [
            { headline: this.brief.hook, supporting: this.brief.insight },
            { headline: this.brief.headline, supporting: this.brief.scenario },
            { headline: this.brief.cta, supporting: this.brief.supporting_copy }
          ][index];
        },

        init: function () {
          this.persona = document.getElementById("studio-persona").value;
          this.city = document.getElementById("studio-city").value;
          this.angle = document.getElementById("studio-angle").value;
          this.language = this.$el.dataset.contentLanguage || this.language;
          this.$watch("format", function () {
            this.canvasReady = false;
            this.renderCurrent();
          }.bind(this));
          this.refreshLibrary();
        },

        payload: function (mode, field) {
          var body = {
            mode: mode || this.mode,
            persona: this.persona,
            city: this.city,
            objective: this.objective,
            format: this.format,
            language: this.language,
            custom_angle: this.customAngle,
            angle: this.angle,
            avoid: this.avoid
          };
          if (field) {
            body.mode = this.basis.mode;
            body.persona = this.basis.persona;
            body.city = this.basis.city;
            body.objective = this.basis.objective;
            body.language = this.briefLanguage;
            body.custom_angle = this.basis.customAngle;
            body.angle = this.basis.angle;
            body.field = field;
            body.brief = this.brief;
          }
          return body;
        },

        rememberAngle: function (brief) {
          // Hook and headline too: two briefs can have different titles and still say the same.
          [brief.angle_title, brief.hook, brief.headline].forEach(function (text) {
            if (text && this.avoid.indexOf(text) === -1) this.avoid.push(text);
          }, this);
          this.avoid = this.avoid.slice(-36);
          saveAvoid(this.avoid);
        },

        generateConcept: function (mode) {
          var self = this;
          if (this.busy || this.imageBusy || this.videoBusy) return Promise.resolve();
          if (mode && mode !== "surprise") this.mode = mode;
          if (this.mode === "custom" && !this.customAngle.trim()) {
            this.error = window.tr("Enter a custom angle.");
            return Promise.resolve();
          }
          this.busy = true;
          this.error = "";
          this.offerTemplate = false;
          this.status = window.tr("Generating the brief…");
          var requestedMode = mode || this.mode;
          var asked = this.payload(requestedMode);
          return request("/creative-concept-live", asked).then(function (data) {
            self.brief = data.brief;
            self.basis = Object.assign({}, data.basis, {
              mode: asked.mode, objective: asked.objective, customAngle: asked.mode === "custom" ? asked.custom_angle : ""
            });
            self.briefLanguage = data.basis.language;
            self.layout = "";
            // The picture of the previous brief must not appear under this one, unless the visitor locked it.
            if (!self.keepImage) {
              self.image = null;
              self.canvasReady = false;
            }
            self.source = data.source;
            self.left = typeof data.left === "number" ? data.left : null;
            self.rememberAngle(data.brief);
            self.status = data.source === "ai"
              ? window.tr("AI brief ready. Claims checked.")
              : window.tr("Using a checked template brief because AI text is unavailable.");
            if (!self.isOfficeScenario()) self.chatStoryActive = false;
            self.updateImageLabel();
            self.mode = requestedMode === "surprise" ? "generate" : self.mode;
            self.imageError = "";
            if (!self.keepImage || !self.image) return self.generateImage();
            return self.renderCurrent();
          }).catch(function (error) {
            self.error = error.message;
            self.status = "";
            self.offerTemplate = error.status === 429 || error.status === 503;
          }).finally(function () {
            self.busy = false;
          });
        },

        templateAdvert: function () {
          var self = this;
          if (this.busy || this.imageBusy || this.videoBusy) return Promise.resolve();
          this.busy = true;
          var objective = this.objective;
          // Only the "existing" mode shows the angle control; otherwise the server picks an angle for the persona.
          return request("/creative-draft", {
            persona: this.persona, angle: this.mode === "existing" ? this.angle : "", hook: "question", language: this.language
          }).then(function (draft) {
            var story = draft.story || [];
            self.basis = Object.assign({}, draft.basis, { mode: "existing", objective: objective, customAngle: "" });
            self.briefLanguage = draft.basis.language;
            self.layout = "";
            self.source = "template";
            self.brief = {
              angle_title: draft.headline.slice(0, 60), insight: story[0] || draft.subline,
              scenario: story[1] || draft.subline, hook: draft.headline, headline: draft.headline,
              supporting_copy: draft.subline, cta: draft.cta, visual_direction: "", image_prompt: "", people: "none"
            };
            return window.bbCreativePicture(draft.art).then(function (image) {
              self.image = image;
              self.imageSource = "template";
              self.updateImageLabel();
              if (!self.isOfficeScenario()) self.chatStoryActive = false;
              self.error = "";
              self.offerTemplate = false;
              self.status = window.tr("Template advert ready. It is not AI-generated.");
              return self.renderCurrent();
            });
          }).catch(function (error) {
            self.error = error.message;
          }).finally(function () {
            self.busy = false;
          });
        },

        regenerate: function (field) {
          var self = this;
          if (!this.brief || this.busy || this.videoBusy) return Promise.resolve();
          this.busy = true;
          this.error = "";
          this.status = window.tr("Regenerating {field}…", { field: window.tr(FIELD_NAMES[field] || field) });
          return request("/creative-concept-live", this.payload("", field))
            .then(function (data) {
              self.brief = data.brief;
              // One field restored from a template does not turn an AI brief into a template brief.
              if (data.source === "ai") self.source = "ai";
              if (!self.isOfficeScenario()) self.chatStoryActive = false;
              self.updateImageLabel();
              self.left = typeof data.left === "number" ? data.left : null;
              self.status = data.source === "ai"
                ? window.tr("The brief field has been regenerated.")
                : window.tr("The field was restored from a checked template.");
              return self.renderCurrent();
            }).catch(function (error) {
              self.error = error.message;
              self.status = "";
            }).finally(function () {
              self.busy = false;
            });
        },

        selectStyle: function (value) {
          if (this.busy || this.imageBusy || this.videoBusy) return Promise.resolve();
          this.style = value;
          if (this.brief) return this.generateImage(true);
          return Promise.resolve();
        },

        updateImageLabel: function () {
          this.imageLabel = this.baked(this.imageSource === "template" ? "template" : "ai");
          if (this.imageSource === "ai" && this.imageShowsPeople) {
            this.imageLabel += " · " + this.baked("person");
          }
        },

        generateImage: function (again) {
          var self = this;
          // A failed retry leaves the AI image that is already there; a new concept needs a new picture.
          var held = again && this.image && this.imageSource === "ai";
          var people = Boolean(this.brief) && this.brief.people === "illustrative";
          if (!this.brief || !this.brief.image_prompt || this.imageBusy || this.videoBusy) return Promise.resolve();
          this.imageBusy = true;
          this.imageError = "";
          this.error = "";
          this.canvasReady = false;
          return request("/creative-image-live", {
            prompt: this.brief.image_prompt,
            style: this.style,
            language: this.briefLanguage
          }).then(function (data) {
            if (typeof data.left === "number") self.imagesLeft = data.left;
            return loadImage(data.image).then(function (image) {
              self.image = image;
              self.imageSource = "ai";
              self.imageShowsPeople = people;
              self.imageModel = data.model;
              self.updateImageLabel();
              self.status = window.tr("Image ready. Text fit checked for this format.");
              return self.renderCurrent();
            });
          }).catch(function (error) {
            if (error.reason === "visitor_limit") self.imagesLeft = 0;
            if (held) {
              self.imageError = error.message;
              self.status = window.tr("No new image was made; the previous image is kept.");
              return self.renderCurrent();
            }
            return self.loadTemplateArtwork().then(function () {
              self.status = error.reason === "visitor_limit"
                ? window.tr("You have used your images for this hour; showing a template drawing instead.")
                : error.reason === "daily_limit"
                  ? window.tr("The free images for today are used up; showing a template drawing instead.")
                  : error.reason === "timeout"
                    ? window.tr("The AI image took too long; showing a template drawing instead. You can try again.")
                    : window.tr("AI image generation is unavailable; showing a template drawing instead.");
            }).catch(function (fallbackError) {
              self.imageError = fallbackError.message;
              self.status = "";
            });
          }).finally(function () {
            self.imageBusy = false;
          });
        },

        loadTemplateArtwork: function () {
          var self = this;
          if (!window.bbCreativePicture) {
            return Promise.reject(new Error(window.tr("The template drawing could not be loaded.")));
          }
          return request("/creative-draft", {
            persona: this.basis.persona,
            angle: this.basis.angle,
            hook: "question",
            language: this.briefLanguage
          }).then(function (draft) {
            return window.bbCreativePicture(draft.art).then(function (image) {
              self.image = image;
              self.imageSource = "template";
              self.imageModel = "";
              self.updateImageLabel();
              self.imageError = "";
              return self.renderCurrent();
            });
          });
        },

        renderCurrent: function () {
          var self = this;
          if (!this.brief || !this.image) return Promise.resolve();
          try {
            if (this.chatStoryActive && this.isOfficeScenario()) {
              this.composeChatStory();
            } else if (this.format === "carousel") {
              this.canvasReady = false;
              this.$nextTick(function () {
                var fits = true;
                self.root().querySelectorAll("[data-studio-carousel]").forEach(function (canvas, index) {
                  if (!self.renderCarousel(canvas, index)) fits = false;
                });
                self.canvasReady = fits;
              });
            } else {
              this.compose(this.$refs.canvas, this.format);
            }
            if (this.variationsOpen) {
              this.$nextTick(function () {
                self.root().querySelectorAll("[data-studio-variation]").forEach(function (canvas) {
                  self.renderVariation(canvas, canvas.dataset.format);
                });
              });
            }
          } catch (error) {
            this.canvasReady = false;
            this.error = error.message;
          }
          return Promise.resolve();
        },

﻿        effectiveLayout: function (format) {
          var fams = window.bbCreativeLayouts;
          if (!fams || !this.brief) return "editorial";
          var scope = format === "carousel" ? "carousel" : format;
          var keys = fams.keys(scope);
          if (this.layout && keys.indexOf(this.layout) >= 0) return this.layout;
          return fams.autoFor(this.brief, this.basis || {}, scope, (this.basis && this.basis.persona) || this.persona);
        },

        layoutList: function () {
          var fams = window.bbCreativeLayouts;
          if (!fams) return [];
          var names = fams.names(document.documentElement.lang === "de" ? "de" : "en");
          return fams.keys(this.format === "carousel" ? "carousel" : this.format).map(function (key) {
            return { key: key, label: names[key] };
          });
        },

        layoutName: function () {
          var fams = window.bbCreativeLayouts;
          if (!fams || !this.brief) return "";
          var key = this.effectiveLayout(this.format === "carousel" ? "carousel" : this.format);
          return fams.name(key, document.documentElement.lang === "de" ? "de" : "en");
        },

        setLayout: function (value) {
          if (this.videoBusy) return Promise.resolve();
          this.layout = value || "";
          if (this.basis) this.basis = Object.assign({}, this.basis, { layout: this.layout || "" });
          this.status = this.layout ? window.tr("Layout changed. Copy and image stay as they are.") : window.tr("Layout chosen automatically. Copy and image stay as they are.");
          return this.renderCurrent();
        },

        nextLayout: function () {
          var fams = window.bbCreativeLayouts;
          if (!fams || !this.brief || this.videoBusy) return Promise.resolve();
          var scope = this.format === "carousel" ? "carousel" : this.format;
          var current = this.effectiveLayout(scope);
          var next = fams.nextKey(current, this.format);
          this.layout = next;
          if (this.basis) this.basis = Object.assign({}, this.basis, { layout: next });
          this.status = window.tr("New layout drawn. Copy and image stay as they are.");
          return this.renderCurrent();
        },

        compose: function (canvas, format, moment, cardIndex) {
          var fams = window.bbCreativeLayouts;
          if (!fams) throw new Error(window.tr("The advert renderer could not be loaded."));
          if (!this.brief || !this.image) return true;
          var size = canvasSize(format);
          var w = size[0], h = size[1];
          if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
          var ctx = canvas.getContext("2d");
          var isCard = cardIndex !== undefined && cardIndex !== null;
          var effective = isCard ? "carousel" : format;
          var family = this.effectiveLayout(effective);
          // Technical attribution stays in the studio and the library record; only the necessary
          // disclosure (fictional people) is printed on the advert itself.
          var printed = this.imageSource === "ai" && this.imageShowsPeople ? this.baked("person") : "";
          var result = fams.draw(ctx, {
            w: w, h: h, format: effective, cardIndex: isCard ? cardIndex : null,
            moment: moment === undefined || moment === null ? null : moment,
            brief: this.brief, basis: this.basis || {}, image: this.image, cta: this.brief.cta || "",
            layout: family, persona: this.persona, language: this.briefLanguage,
            disclosure: printed,
            strings: { fiction: this.baked("fiction"), perDish: this.baked("perDish"), toPrice: this.baked("toPrice") }
          });
          var isMain = canvas === this.$refs.canvas;
          if (!result.ok) return this.compositionFailed(isMain, canvas, window.tr(result.error || "The advert text does not fit this layout."));
          if (isMain) { this.canvasReady = true; this.error = ""; }
          return true;
        },

        renderCarousel: function (canvas, index) {
          if (!this.brief || !this.image || index < 0 || index > 2) return false;
          var result = this.compose(canvas, "portrait", null, index);
          if (!result) {
            this.canvasReady = false;
            return false;
          }
          var ctx = canvas.getContext("2d");
          var size = canvasSize("portrait");
          var label = this.baked("card").replace("{n}", index + 1);
          ctx.font = "500 19px 'DM Sans', Arial, sans-serif";
          var width = ctx.measureText(label).width + 32;
          ctx.fillStyle = "#FFFAF6";
          ctx.beginPath();
          ctx.roundRect(size[0] - width - 42, 38, width, 42, 21);
          ctx.fill();
          ctx.fillStyle = "#500D28";
          ctx.textBaseline = "middle";
          ctx.fillText(label, size[0] - width - 26, 59);
          return true;
        },

        downloadCarouselCard: function (index) {
          var self = this;
          var canvas = this.root().querySelectorAll("[data-studio-carousel]")[index];
          if (!canvas || !this.canvasReady) return Promise.resolve();
          return new Promise(function (resolve, reject) {
            canvas.toBlob(function (blob) {
              if (!blob) {
                reject(new Error(window.tr("The advert image could not be prepared.")));
                return;
              }
              resolve(blob);
            }, "image/png");
          }).then(function (blob) {
            downloadBlob(blob, "bella-bona-creative-carousel-" + (index + 1) + ".png");
          }).catch(function (error) {
            self.error = error.message;
          });
        },

        isOfficeScenario: function () {
          var text = this.brief ? this.brief.scenario : "";
          return /(office|team|meeting|colleague|workplace|büro|kolleg|besprech|arbeitsplatz)/i.test(text);
        },

﻿        composeChatStory: function () {
          var fams = window.bbCreativeLayouts;
          if (!fams) throw new Error(window.tr("The advert renderer could not be loaded."));
          var canvas = this.$refs.chatCanvas;
          var size = canvasSize("square");
          var w = size[0], h = size[1];
          if (canvas.width !== w || canvas.height !== h) {
            canvas.width = w;
            canvas.height = h;
          }
          var ctx = canvas.getContext("2d");
          var result = fams.draw(ctx, {
            w: w, h: h, format: "chat", cardIndex: null, moment: null,
            brief: this.brief, basis: this.basis || {}, image: this.image, cta: this.brief.cta || "",
            layout: "chat", persona: this.persona, language: this.briefLanguage,
            disclosure: this.imageSource === "ai" && this.imageShowsPeople ? this.baked("person") : "",
            strings: { fiction: this.baked("fiction"), perDish: this.baked("perDish"), toPrice: this.baked("toPrice") }
          });
          if (!result.ok) {
            this.canvasReady = false;
            this.error = window.tr(result.error || "The advert text does not fit this layout.");
            return false;
          }
          this.canvasReady = true;
          this.error = "";
          return true;
        },

        toggleChatStory: function () {
          if (!this.isOfficeScenario()) return;
          if (!this.chatStoryActive && (this.format === "video" || this.format === "carousel")) this.format = "square";
          this.chatStoryActive = !this.chatStoryActive;
          return this.renderCurrent();
        },

        compositionFailed: function (isMain, canvas, message) {
          this.error = message;
          if (isMain) {
            this.canvasReady = false;
          } else {
            canvas.dataset.error = message;
          }
          return false;
        },

        renderVariation: function (canvas, format) {
          if (!this.brief || !this.image) return false;
          return this.compose(canvas, format);
        },

        activeCanvas: function () {
          if (this.chatStoryActive) return this.$refs.chatCanvas;
          if (this.format === "carousel") return this.root().querySelector("[data-studio-carousel]");
          return this.$refs.canvas;
        },

        recordVideo: function () {
          var self = this;
          if (!this.canRecord || !window.bbCreativeRecord || !this.brief || !this.image) {
            return Promise.reject(new Error(window.tr("Video recording is not available in this browser.")));
          }
          var canvas = this.$refs.canvas;
          if (!this.compose(canvas, "video", 0)) {
            return Promise.reject(new Error(this.error || window.tr("The advert does not fit the video canvas.")));
          }
          return window.bbCreativeRecord(canvas, null, null, function (target, progress) {
            return self.compose(target, "video", progress);
          }).then(function (blob) {
            self.compose(canvas, "video", 0);
            return blob;
          }, function (error) {
            self.compose(canvas, "video", 0);
            throw error;
          });
        },

        selectFormat: function (format) {
          if (this.videoBusy) return;
          this.chatStoryActive = false;
          this.format = format;
          this.variationsOpen = false;
        },

        createVariations: function () {
          var formats = ["square", "portrait", "landscape"].filter(function (item) { return item !== this.format; }, this);
          this.variations = formats.map(function (item) { return { format: item }; });
          this.variationsOpen = !this.variationsOpen;
          if (this.variationsOpen) {
            var self = this;
            this.$nextTick(function () {
              self.root().querySelectorAll("[data-studio-variation]").forEach(function (canvas) {
                self.renderVariation(canvas, canvas.dataset.format);
              });
            });
          }
        },

        toggleImageLock: function () {
          if (this.videoBusy) return;
          this.keepImage = !this.keepImage;
        },

        openLibrary: function () {
          var self = this;
          this.libraryOpen = true;
          this.libraryError = "";
          window.setTimeout(function () { self.$refs.libraryClose.focus(); }, 60);
          this.refreshLibrary().catch(function (error) { self.libraryError = error.message; });
        },

        closeLibrary: function () {
          var self = this;
          if (!this.libraryOpen) return;
          this.libraryOpen = false;
          this.$nextTick(function () { self.$refs.libraryTrigger.focus(); });
        },

        trapFocus: function (event) {
          var items = Array.prototype.filter.call(
            event.currentTarget.querySelectorAll("button:not([disabled])"),
            function (item) { return item.offsetParent !== null; });
          if (!items.length) return;
          var first = items[0], last = items[items.length - 1];
          if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
          else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        },

        refreshLibrary: function () {
          var self = this;
          return readCreatives().then(function (records) {
            self.libraryUrls.forEach(function (url) { URL.revokeObjectURL(url); });
            self.libraryUrls = [];
            self.savedCreatives = records.map(function (record) {
              var previewUrl = URL.createObjectURL(record.image);
              self.libraryUrls.push(previewUrl);
              return {
                id: record.id,
                image: record.image,
                exportBlob: record.exportBlob || null,
                cards: record.cards || [],
                exportType: record.exportType || "",
                headline: record.headline,
                format: record.format,
                layoutName: record.layout && window.bbCreativeLayouts ? window.tr(window.bbCreativeLayouts.name(record.layout, window.document.documentElement.lang === "de" ? "de" : "en")) : "",
                source: record.source,
                imageLabel: record.imageLabel || window.tr("Template drawing (not AI-generated)"),
                createdLabel: new Date(record.createdAt).toLocaleDateString(window.bbLocale),
                previewUrl: previewUrl
              };
            });
          });
        },

        saveCreative: function () {
          var self = this;
          if (!this.canvasReady || this.saving || this.videoBusy) return Promise.resolve();
          this.saving = true;
          this.videoBusy = this.format === "video";
          this.libraryError = "";
          var exportBlob = null;
          var cards = [];
          // Taken before the picture is prepared, so the entry describes the advert that was on screen.
          var entry = {
            headline: this.brief.headline,
            brief: JSON.parse(JSON.stringify(this.brief)),
            basis: JSON.parse(JSON.stringify(Object.assign({}, this.basis, { layout: this.effectiveLayout(this.format === "carousel" ? "carousel" : this.format) }))),
            layout: this.effectiveLayout(this.format === "carousel" ? "carousel" : this.format),
            format: this.format,
            source: this.imageSource,
            imageLabel: this.imageLabel
          };
          var exportPromise = this.format === "video"
            ? this.recordVideo().then(function (blob) { exportBlob = blob; })
            : Promise.resolve();
          return exportPromise.then(function () {
            var canvas = self.activeCanvas();
            if (!canvas) throw new Error(window.tr("The advert image could not be prepared."));
            return new Promise(function (resolve, reject) {
              canvas.toBlob(function (blob) {
                if (!blob) {
                  reject(new Error(window.tr("The advert image could not be prepared.")));
                  return;
                }
                resolve(blob);
              }, "image/png");
            });
          }).then(function (blob) {
            if (self.format !== "carousel" || self.chatStoryActive) return blob;
            return Promise.all(Array.prototype.map.call(
              self.root().querySelectorAll("[data-studio-carousel]"),
              function (canvas) { return new Promise(function (resolve) { canvas.toBlob(resolve, "image/png"); }); }
            )).then(function (blobs) { cards = blobs.filter(Boolean); return blob; });
          }).then(function (blob) {
            return saveCreativeRecord(Object.assign(entry, {
              id: Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8),
              image: blob,
              exportBlob: exportBlob,
              cards: cards,
              exportType: exportBlob ? exportBlob.type : "",
              createdAt: Date.now()
            }));
          }).then(function () {
            return self.refreshLibrary();
          }).then(function () {
            self.status = window.tr("Saved in your browser library.");
          }).catch(function (error) {
            self.libraryError = error.message;
            self.error = error.message;
          }).finally(function () {
            self.saving = false;
            self.videoBusy = false;
          });
        },

        removeSaved: function (id) {
          var self = this;
          return deleteCreativeRecord(id).then(function () {
            return self.refreshLibrary();
          }).catch(function (error) {
            self.libraryError = error.message;
          });
        },

        downloadSaved: function (item) {
          if (item.cards.length) {
            item.cards.forEach(function (card, index) {
              downloadBlob(card, "bella-bona-creative-carousel-" + (index + 1) + ".png");
            });
            return;
          }
          var blob = item.exportBlob || item.image;
          var extension = item.exportType && /mp4/i.test(item.exportType) ? "mp4"
            : item.exportType ? "webm" : "png";
          downloadBlob(blob, "bella-bona-creative-" + item.format + "." + extension);
        },

        downloadCreative: function () {
          var self = this;
          if (!this.canvasReady) return Promise.resolve();
          if (this.format === "carousel" && !this.chatStoryActive) {
            return this.carouselCards.reduce(function (done, item) {
              return done.then(function () { return self.downloadCarouselCard(item.index); });
            }, Promise.resolve());
          }
          if (this.format === "video" && !this.chatStoryActive) {
            if (this.videoBusy) return Promise.resolve();
            this.videoBusy = true;
            this.error = "";
            this.status = window.tr("Recording the animated creative…");
            return this.recordVideo().then(function (blob) {
              var extension = /mp4/i.test(blob.type) ? "mp4" : "webm";
              downloadBlob(blob, "bella-bona-creative-video." + extension);
              self.status = window.tr("Animated creative downloaded. This is not AI video.");
            }).catch(function (error) {
              self.error = error.message;
              self.status = "";
            }).finally(function () {
              self.videoBusy = false;
            });
          }
          var canvas = this.activeCanvas();
          if (!canvas) return Promise.resolve();
          return new Promise(function (resolve, reject) {
            canvas.toBlob(function (blob) {
              if (!blob) {
                reject(new Error(window.tr("The advert image could not be prepared.")));
                return;
              }
              resolve(blob);
            }, "image/png");
          }).then(function (blob) {
            downloadBlob(blob, "bella-bona-creative-" + self.format + ".png");
          }).catch(function (error) {
            self.error = error.message;
          });
        }
      };
    });
  });
})();
