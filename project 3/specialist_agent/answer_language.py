"""Reviewed presentation patterns for immutable shopping decisions."""

import re

from .attributes import words


_MESSAGES = {
    "add_to_cart": (
        "I can't change your cart. Open the product on Tunisianet and use its Add to cart button.",
        "Je ne peux pas modifier votre panier. Ouvrez le produit sur Tunisianet et utilisez son bouton Ajouter au panier.",
        "لا يمكنني تعديل سلتك. افتح المنتج على Tunisianet واستخدم زر الإضافة إلى السلة.",
    ),
    "pick": (
        "I'd pick {name} among the listings I verified{details}.",
        "Parmi les produits vérifiés, je choisirais {name}{details}.",
        "من بين المنتجات التي تحققت منها، أوصي بـ {name}{details}.",
    ),
    "inspect": (
        "{name} - {label}: {value}.",
        "{name} — {label} : {value}.",
        "{name} — {label}: {value}.",
    ),
    "field_unknown": (
        "I couldn't verify the current {label} for {name}.",
        "Je n’ai pas pu vérifier {label} pour {name}.",
        "لم أتمكن من التحقق من {label} الحالي لـ {name}.",
    ),
    "unknown": ("unverified", "non vérifié", "غير مؤكد"),
    "in_stock": ("in stock", "en stock", "متوفر في المخزون"),
    "on_order": ("available on order", "sur commande", "متوفر حسب الطلب"),
    "arriving": ("listed as arriving", "en arrivage", "قيد الوصول"),
    "unavailable": ("unavailable", "indisponible", "غير متوفر"),
    "out_of_stock": ("out of stock", "en rupture de stock", "نفد من المخزون"),
    "least": (
        "It had the lowest price I verified.",
        "C’est le prix vérifié le plus bas.",
        "هذا أقل سعر تمكنت من التحقق منه.",
    ),
    "near": (
        "Its verified price is {price} against your {budget} budget.",
        "Son prix vérifié est de {price} pour un budget de {budget}.",
        "سعره المؤكد {price} وميزانيتك {budget}.",
    ),
    "preference": (
        "It meets your preference for {fields}.",
        "Ce produit répond à votre préférence pour {fields}.",
        "يلبّي هذا المنتج تفضيلك المتعلق بـ {fields}.",
    ),
    "partial": (
        "I couldn't finish checking all the other listings.",
        "Je n’ai pas pu vérifier toutes les autres offres.",
        "لم أتمكن من التحقق من جميع العروض الأخرى.",
    ),
    "use_unknown": (
        "I couldn't verify suitability for {use} from the listing.",
        "L’annonce ne m’a pas permis de confirmer que le produit convient à cet usage : {use}.",
        "لم أتمكن من تأكيد ملاءمة المنتج لهذا الاستخدام من الإعلان: {use}.",
    ),
    "details_unknown": (
        "I couldn't verify: {details}.",
        "Je n’ai pas pu vérifier : {details}.",
        "لم أتمكن من التحقق مما يلي: {details}.",
    ),
    "stale": (
        "The price or availability check has expired. I need a fresh read before I can recommend a product.",
        "La vérification du prix ou du stock a expiré. Je dois relire la fiche avant de recommander un produit.",
        "انتهت صلاحية التحقق من السعر أو المخزون. أحتاج إلى قراءة حديثة قبل التوصية بمنتج.",
    ),
    "related_only": (
        "The search returned related items, but none sold the product you asked for.",
        "Les offres trouvées sont liées à votre demande, mais aucune ne vend le produit recherché.",
        "العروض التي وجدتها مرتبطة بطلبك، لكن أياً منها لا يبيع المنتج المطلوب.",
    ),
    "no_match": (
        "I didn't find a verified match among the listings I checked.",
        "Je n’ai trouvé aucun produit répondant aux critères parmi les offres vérifiées.",
        "لم أجد منتجًا مؤكد المطابقة ضمن العروض التي فحصتها.",
    ),
    "inconclusive": (
        "I couldn't confirm a match from the pages I could check.",
        "Je n’ai pas pu confirmer de résultat sur les pages consultées.",
        "لم أتمكن من تأكيد نتيجة مطابقة من الصفحات التي فحصتها.",
    ),
    "cheapest_unknown": (
        "I couldn't establish the cheapest option from verified comparable prices.",
        "Je n’ai pas pu établir l’option la moins chère à partir de prix comparables et vérifiés.",
        "لم أتمكن من تحديد الخيار الأرخص من أسعار مؤكدة وقابلة للمقارنة.",
    ),
    "near_unknown": (
        "I couldn't establish which listing is closest to your budget.",
        "Je n’ai pas pu établir quelle offre se rapproche le plus de votre budget.",
        "لم أتمكن من تحديد العرض الأقرب إلى ميزانيتك.",
    ),
    "no_budget_match": (
        "I found no matching listings within {budget} on the pages I checked.",
        "Je n’ai trouvé aucune offre correspondant à votre demande dans la limite de {budget} sur les pages consultées.",
        "لم أجد عرضًا مطابقًا ضمن ميزانية {budget} في الصفحات التي فحصتها.",
    ),
    "no_fit": (
        "I couldn't verify compatibility with the exact model {reference} from the listings I checked.",
        "Je n’ai pas pu confirmer la compatibilité avec le modèle exact {reference}.",
        "لم أتمكن من تأكيد التوافق مع الطراز المحدد {reference}.",
    ),
    "fit": (
        "The retailer lists {name} as compatible with model {reference} for {target}.",
        "Le vendeur indique que {name} est compatible avec le modèle {reference} de {target}.",
        "يذكر المتجر أن {name} متوافق مع الطراز {reference} من {target}.",
    ),
    "general_accessory": (
        "Here's an accessory to consider for {target}. I couldn't confirm the exact fit.",
        "Voici un accessoire à envisager pour {target}. Je n’ai pas pu confirmer la compatibilité exacte.",
        "إليك ملحقًا يمكنك النظر فيه لـ {target}. لم أتمكن من تأكيد التوافق الدقيق.",
    ),
    "which_item": (
        "Which product should I check? Give its name or number from the last answer.",
        "Quel produit dois-je vérifier ? Donnez son nom ou son numéro dans la dernière réponse.",
        "أي منتج تريد أن أتحقق منه؟ اذكر اسمه أو رقمه من الرد الأخير.",
    ),
    "which_cart": (
        "Which cart item should I use? Give its item number.",
        "Quel article du panier dois-je utiliser ? Donnez son numéro.",
        "أي عنصر في السلة تقصد؟ اذكر رقمه.",
    ),
    "which_refine": (
        "Which item do you want to change? Give its product name or number.",
        "Quel article souhaitez-vous modifier ? Donnez son nom ou son numéro.",
        "أي عنصر تريد تعديل طلبه؟ اذكر اسمه أو رقمه.",
    ),
    "model_question": (
        "What is the exact model number? I need it to check what fits.",
        "Quel est le numéro de modèle exact ? J’en ai besoin pour vérifier la compatibilité.",
        "ما رقم الطراز بالتحديد؟ أحتاج إليه للتحقق من التوافق.",
    ),
    "amount_question": (
        "Could you confirm the product and budget in DT for each item?",
        "Pouvez-vous confirmer le produit et le budget en DT pour chaque article ?",
        "هل يمكنك تأكيد المنتج والميزانية بالدينار لكل عنصر؟",
    ),
    "compare": (
        "Comparing {first} and {second}, in that order: {details}.",
        "Comparaison de {first} puis de {second}, dans cet ordre : {details}.",
        "مقارنة {first} ثم {second} بهذا الترتيب: {details}.",
    ),
    "no_difference": (
        "I couldn't verify a difference on shared facts for {first} and {second}.",
        "Je n’ai pas pu vérifier de différence entre {first} et {second} sur les critères communs.",
        "لم أتمكن من تأكيد فرق بين {first} و{second} في المعلومات المشتركة.",
    ),
    "need_two": (
        "I need two verified products to compare.",
        "Il me faut deux produits vérifiés pour les comparer.",
        "أحتاج إلى منتجين متحقق منهما للمقارنة.",
    ),
    "versus": ("versus", "contre", "مقابل"),
    "price": ("price", "prix", "السعر"),
    "availability": ("availability", "disponibilité", "التوفر"),
    "warranty": ("warranty", "garantie", "الضمان"),
    "over_budget": (
        "I ruled out {count} listing{s} outside your price limit.",
        "Offres écartées pour dépassement du budget : {count}.",
        "عدد العروض المستبعدة لتجاوز الميزانية: {count}.",
    ),
    "greet": (
        "Tell me what you're looking for on Tunisianet, or paste a product link.",
        "Dites-moi ce que vous cherchez sur Tunisianet ou collez un lien de produit.",
        "أخبرني بما تبحث عنه على Tunisianet أو أرسل رابط المنتج.",
    ),
    "empty_cart": (
        "Your Tunisianet cart is empty.",
        "Votre panier Tunisianet est vide.",
        "سلة Tunisianet فارغة.",
    ),
    "cart_contents": (
        "Your cart has {rows}.",
        "Votre panier contient {rows}.",
        "تحتوي سلتك على {rows}.",
    ),
    "cart_total": (
        "Your total is {total}.",
        "Le total est de {total}.",
        "المجموع {total}.",
    ),
    "checkout": (
        "Review it in Cart, then select Continue to checkout.",
        "Vérifiez le panier, puis choisissez de poursuivre la commande.",
        "راجع السلة ثم اختر المتابعة إلى إتمام الطلب.",
    ),
    "language_fallback": (
        "I can provide this result in English.",
        "Je peux donner ce résultat en anglais.",
        "يمكنني عرض هذه النتيجة بالإنجليزية.",
    ),
}


def say(locale, key, **values):
    index = {"fr": 1, "ar": 2, "tn": 2}.get(locale, 0)
    return _MESSAGES[key][index].format(**values)


def detect_locale(message, proposed=None, previous=None):
    if re.search(r"[\u0600-\u06ff]", message):
        return "tn" if proposed == "tn" else "ar"
    text = words(message)
    if re.match(r"^(?:find|show|i need|i want|what|which|how much|is this)\b", text):
        return "en"
    if re.search(
        r"\b(?:cherche|recherche|je veux|je voudrais|trouve|moins de|au plus|en stock|quel|quelle|combien|panier|numero|annule|bonjour|salut|merci)\b",
        text,
    ):
        return "fr"
    if re.search(r"\b(?:under|cheapest|how much)\b", text):
        return "en"
    return proposed if proposed in {"fr", "ar", "tn"} else previous or "en"
