(function() {
    var isExamMode = document.querySelector('div.ans-cc-exam') !== null;
    if (isExamMode) {
        var selectors = ['.singleoption', '.mulChoice', '.judgeoption'];
        for (var s = 0; s < selectors.length; s++) {
            var answers = document.querySelectorAll(selectors[s]);
            if (answers.length > 0) {
                // 触发 Zepto tap 事件
                var touchEndEvent = new TouchEvent('touchend', {
                    bubbles: true,
                    cancelable: true,
                    touches: [new Touch({identifier: 0, target: answers[0]})]
                });
                answers[0].dispatchEvent(touchEndEvent);
                answers[0].click();
                return 'exam-selected via ' + selectors[s];
            }
        }
    } else {
        var answers = document.querySelectorAll('.Answer');
        if (answers.length > 0) {
            answers[0].click();
            return 'homework-selected via .Answer';
        }
    }
    return 'no-option';
})();