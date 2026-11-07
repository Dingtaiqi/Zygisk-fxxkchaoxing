(function() {
    var answers = __ANSWERSJSON__;
    var completions = document.querySelectorAll('div.completionList');
    var filled = 0;
    for (var i = 0; i < answers.length && i < completions.length; i++) {
        var ta = completions[i].querySelector('textarea');
        if (ta) {
            ta.value = answers[i];
            ta.dispatchEvent(new Event('input', {bubbles:true}));
            ta.dispatchEvent(new Event('change', {bubbles:true}));
            filled++;
        } else {
            // 尝试UEditor
            var ed = completions[i].querySelector('.editorItem, .jdt');
            if (ed && window.editors && window.editors[i]) {
                try { window.editors[i].ueditor.setContent(answers[i]); filled++; } catch(e) {}
            }
        }
    }
    return '分录题已填 ' + filled + '/' + answers.length + ' 空';
})();