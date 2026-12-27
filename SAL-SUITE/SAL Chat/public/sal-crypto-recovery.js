/* Local QR encoder: Kazuhiko Arase, MIT; bundled from qrcode-terminal. */
(()=>{const modules={"./QR8bitByte":function(module,exports,require){
var QRMode = require('./QRMode');

function QR8bitByte(data) {
	this.mode = QRMode.MODE_8BIT_BYTE;
	this.data = data;
}

QR8bitByte.prototype = {

	getLength : function() {
		return this.data.length;
	},
	
	write : function(buffer) {
		for (var i = 0; i < this.data.length; i++) {
			// not JIS ...
			buffer.put(this.data.charCodeAt(i), 8);
		}
	}
};

module.exports = QR8bitByte;

},
"./QRBitBuffer":function(module,exports,require){
function QRBitBuffer() {
	this.buffer = [];
	this.length = 0;
}

QRBitBuffer.prototype = {

	get : function(index) {
		var bufIndex = Math.floor(index / 8);
		return ( (this.buffer[bufIndex] >>> (7 - index % 8) ) & 1) == 1;
	},
	
	put : function(num, length) {
		for (var i = 0; i < length; i++) {
			this.putBit( ( (num >>> (length - i - 1) ) & 1) == 1);
		}
	},
	
	getLengthInBits : function() {
		return this.length;
	},
	
	putBit : function(bit) {
	
		var bufIndex = Math.floor(this.length / 8);
		if (this.buffer.length <= bufIndex) {
			this.buffer.push(0);
		}
	
		if (bit) {
			this.buffer[bufIndex] |= (0x80 >>> (this.length % 8) );
		}
	
		this.length++;
	}
};

module.exports = QRBitBuffer;

},
"./QRErrorCorrectLevel":function(module,exports,require){
module.exports = {
	L : 1,
	M : 0,
	Q : 3,
	H : 2
};


},
"./QRMaskPattern":function(module,exports,require){
module.exports = {
	PATTERN000 : 0,
	PATTERN001 : 1,
	PATTERN010 : 2,
	PATTERN011 : 3,
	PATTERN100 : 4,
	PATTERN101 : 5,
	PATTERN110 : 6,
	PATTERN111 : 7
};

},
"./QRMath":function(module,exports,require){
var QRMath = {

	glog : function(n) {
	
		if (n < 1) {
			throw new Error("glog(" + n + ")");
		}
		
		return QRMath.LOG_TABLE[n];
	},
	
	gexp : function(n) {
	
		while (n < 0) {
			n += 255;
		}
	
		while (n >= 256) {
			n -= 255;
		}
	
		return QRMath.EXP_TABLE[n];
	},
	
	EXP_TABLE : new Array(256),
	
	LOG_TABLE : new Array(256)

};
	
for (var i = 0; i < 8; i++) {
	QRMath.EXP_TABLE[i] = 1 << i;
}
for (var i = 8; i < 256; i++) {
	QRMath.EXP_TABLE[i] = QRMath.EXP_TABLE[i - 4]
		^ QRMath.EXP_TABLE[i - 5]
		^ QRMath.EXP_TABLE[i - 6]
		^ QRMath.EXP_TABLE[i - 8];
}
for (var i = 0; i < 255; i++) {
	QRMath.LOG_TABLE[QRMath.EXP_TABLE[i] ] = i;
}

module.exports = QRMath;

},
"./QRMode":function(module,exports,require){
module.exports = {
    MODE_NUMBER :       1 << 0,
    MODE_ALPHA_NUM :    1 << 1,
    MODE_8BIT_BYTE :    1 << 2,
    MODE_KANJI :        1 << 3
};

},
"./QRPolynomial":function(module,exports,require){
var QRMath = require('./QRMath');

function QRPolynomial(num, shift) {
	if (num.length === undefined) {
		throw new Error(num.length + "/" + shift);
	}

	var offset = 0;

	while (offset < num.length && num[offset] === 0) {
		offset++;
	}

	this.num = new Array(num.length - offset + shift);
	for (var i = 0; i < num.length - offset; i++) {
		this.num[i] = num[i + offset];
	}
}

QRPolynomial.prototype = {

	get : function(index) {
		return this.num[index];
	},
	
	getLength : function() {
		return this.num.length;
	},
	
	multiply : function(e) {
	
		var num = new Array(this.getLength() + e.getLength() - 1);
	
		for (var i = 0; i < this.getLength(); i++) {
			for (var j = 0; j < e.getLength(); j++) {
				num[i + j] ^= QRMath.gexp(QRMath.glog(this.get(i) ) + QRMath.glog(e.get(j) ) );
			}
		}
	
		return new QRPolynomial(num, 0);
	},
	
	mod : function(e) {
	
		if (this.getLength() - e.getLength() < 0) {
			return this;
		}
	
		var ratio = QRMath.glog(this.get(0) ) - QRMath.glog(e.get(0) );
	
		var num = new Array(this.getLength() );
		
		for (var i = 0; i < this.getLength(); i++) {
			num[i] = this.get(i);
		}
		
		for (var x = 0; x < e.getLength(); x++) {
			num[x] ^= QRMath.gexp(QRMath.glog(e.get(x) ) + ratio);
		}
	
		// recursive call
		return new QRPolynomial(num, 0).mod(e);
	}
};

module.exports = QRPolynomial;

},
"./QRRSBlock":function(module,exports,require){
var QRErrorCorrectLevel = require('./QRErrorCorrectLevel');

function QRRSBlock(totalCount, dataCount) {
	this.totalCount = totalCount;
	this.dataCount  = dataCount;
}

QRRSBlock.RS_BLOCK_TABLE = [

	// L
	// M
	// Q
	// H

	// 1
	[1, 26, 19],
	[1, 26, 16],
	[1, 26, 13],
	[1, 26, 9],
	
	// 2
	[1, 44, 34],
	[1, 44, 28],
	[1, 44, 22],
	[1, 44, 16],

	// 3
	[1, 70, 55],
	[1, 70, 44],
	[2, 35, 17],
	[2, 35, 13],

	// 4		
	[1, 100, 80],
	[2, 50, 32],
	[2, 50, 24],
	[4, 25, 9],
	
	// 5
	[1, 134, 108],
	[2, 67, 43],
	[2, 33, 15, 2, 34, 16],
	[2, 33, 11, 2, 34, 12],
	
	// 6
	[2, 86, 68],
	[4, 43, 27],
	[4, 43, 19],
	[4, 43, 15],
	
	// 7		
	[2, 98, 78],
	[4, 49, 31],
	[2, 32, 14, 4, 33, 15],
	[4, 39, 13, 1, 40, 14],
	
	// 8
	[2, 121, 97],
	[2, 60, 38, 2, 61, 39],
	[4, 40, 18, 2, 41, 19],
	[4, 40, 14, 2, 41, 15],
	
	// 9
	[2, 146, 116],
	[3, 58, 36, 2, 59, 37],
	[4, 36, 16, 4, 37, 17],
	[4, 36, 12, 4, 37, 13],
	
	// 10		
	[2, 86, 68, 2, 87, 69],
	[4, 69, 43, 1, 70, 44],
	[6, 43, 19, 2, 44, 20],
	[6, 43, 15, 2, 44, 16],

	// 11
	[4, 101, 81],
	[1, 80, 50, 4, 81, 51],
	[4, 50, 22, 4, 51, 23],
	[3, 36, 12, 8, 37, 13],

	// 12
	[2, 116, 92, 2, 117, 93],
	[6, 58, 36, 2, 59, 37],
	[4, 46, 20, 6, 47, 21],
	[7, 42, 14, 4, 43, 15],

	// 13
	[4, 133, 107],
	[8, 59, 37, 1, 60, 38],
	[8, 44, 20, 4, 45, 21],
	[12, 33, 11, 4, 34, 12],

	// 14
	[3, 145, 115, 1, 146, 116],
	[4, 64, 40, 5, 65, 41],
	[11, 36, 16, 5, 37, 17],
	[11, 36, 12, 5, 37, 13],

	// 15
	[5, 109, 87, 1, 110, 88],
	[5, 65, 41, 5, 66, 42],
	[5, 54, 24, 7, 55, 25],
	[11, 36, 12],

	// 16
	[5, 122, 98, 1, 123, 99],
	[7, 73, 45, 3, 74, 46],
	[15, 43, 19, 2, 44, 20],
	[3, 45, 15, 13, 46, 16],

	// 17
	[1, 135, 107, 5, 136, 108],
	[10, 74, 46, 1, 75, 47],
	[1, 50, 22, 15, 51, 23],
	[2, 42, 14, 17, 43, 15],

	// 18
	[5, 150, 120, 1, 151, 121],
	[9, 69, 43, 4, 70, 44],
	[17, 50, 22, 1, 51, 23],
	[2, 42, 14, 19, 43, 15],

	// 19
	[3, 141, 113, 4, 142, 114],
	[3, 70, 44, 11, 71, 45],
	[17, 47, 21, 4, 48, 22],
	[9, 39, 13, 16, 40, 14],

	// 20
	[3, 135, 107, 5, 136, 108],
	[3, 67, 41, 13, 68, 42],
	[15, 54, 24, 5, 55, 25],
	[15, 43, 15, 10, 44, 16],

	// 21
	[4, 144, 116, 4, 145, 117],
	[17, 68, 42],
	[17, 50, 22, 6, 51, 23],
	[19, 46, 16, 6, 47, 17],

	// 22
	[2, 139, 111, 7, 140, 112],
	[17, 74, 46],
	[7, 54, 24, 16, 55, 25],
	[34, 37, 13],

	// 23
	[4, 151, 121, 5, 152, 122],
	[4, 75, 47, 14, 76, 48],
	[11, 54, 24, 14, 55, 25],
	[16, 45, 15, 14, 46, 16],

	// 24
	[6, 147, 117, 4, 148, 118],
	[6, 73, 45, 14, 74, 46],
	[11, 54, 24, 16, 55, 25],
	[30, 46, 16, 2, 47, 17],

	// 25
	[8, 132, 106, 4, 133, 107],
	[8, 75, 47, 13, 76, 48],
	[7, 54, 24, 22, 55, 25],
	[22, 45, 15, 13, 46, 16],

	// 26
	[10, 142, 114, 2, 143, 115],
	[19, 74, 46, 4, 75, 47],
	[28, 50, 22, 6, 51, 23],
	[33, 46, 16, 4, 47, 17],

	// 27
	[8, 152, 122, 4, 153, 123],
	[22, 73, 45, 3, 74, 46],
	[8, 53, 23, 26, 54, 24],
	[12, 45, 15, 28, 46, 16],

	// 28
	[3, 147, 117, 10, 148, 118],
	[3, 73, 45, 23, 74, 46],
	[4, 54, 24, 31, 55, 25],
	[11, 45, 15, 31, 46, 16],

	// 29
	[7, 146, 116, 7, 147, 117],
	[21, 73, 45, 7, 74, 46],
	[1, 53, 23, 37, 54, 24],
	[19, 45, 15, 26, 46, 16],

	// 30
	[5, 145, 115, 10, 146, 116],
	[19, 75, 47, 10, 76, 48],
	[15, 54, 24, 25, 55, 25],
	[23, 45, 15, 25, 46, 16],

	// 31
	[13, 145, 115, 3, 146, 116],
	[2, 74, 46, 29, 75, 47],
	[42, 54, 24, 1, 55, 25],
	[23, 45, 15, 28, 46, 16],

	// 32
	[17, 145, 115],
	[10, 74, 46, 23, 75, 47],
	[10, 54, 24, 35, 55, 25],
	[19, 45, 15, 35, 46, 16],

	// 33
	[17, 145, 115, 1, 146, 116],
	[14, 74, 46, 21, 75, 47],
	[29, 54, 24, 19, 55, 25],
	[11, 45, 15, 46, 46, 16],

	// 34
	[13, 145, 115, 6, 146, 116],
	[14, 74, 46, 23, 75, 47],
	[44, 54, 24, 7, 55, 25],
	[59, 46, 16, 1, 47, 17],

	// 35
	[12, 151, 121, 7, 152, 122],
	[12, 75, 47, 26, 76, 48],
	[39, 54, 24, 14, 55, 25],
	[22, 45, 15, 41, 46, 16],

	// 36
	[6, 151, 121, 14, 152, 122],
	[6, 75, 47, 34, 76, 48],
	[46, 54, 24, 10, 55, 25],
	[2, 45, 15, 64, 46, 16],

	// 37
	[17, 152, 122, 4, 153, 123],
	[29, 74, 46, 14, 75, 47],
	[49, 54, 24, 10, 55, 25],
	[24, 45, 15, 46, 46, 16],

	// 38
	[4, 152, 122, 18, 153, 123],
	[13, 74, 46, 32, 75, 47],
	[48, 54, 24, 14, 55, 25],
	[42, 45, 15, 32, 46, 16],

	// 39
	[20, 147, 117, 4, 148, 118],
	[40, 75, 47, 7, 76, 48],
	[43, 54, 24, 22, 55, 25],
	[10, 45, 15, 67, 46, 16],

	// 40
	[19, 148, 118, 6, 149, 119],
	[18, 75, 47, 31, 76, 48],
	[34, 54, 24, 34, 55, 25],
	[20, 45, 15, 61, 46, 16]
];

QRRSBlock.getRSBlocks = function(typeNumber, errorCorrectLevel) {
	
	var rsBlock = QRRSBlock.getRsBlockTable(typeNumber, errorCorrectLevel);
	
	if (rsBlock === undefined) {
		throw new Error("bad rs block @ typeNumber:" + typeNumber + "/errorCorrectLevel:" + errorCorrectLevel);
	}

	var length = rsBlock.length / 3;
	
	var list = [];
	
	for (var i = 0; i < length; i++) {

		var count = rsBlock[i * 3 + 0];
		var totalCount = rsBlock[i * 3 + 1];
		var dataCount  = rsBlock[i * 3 + 2];

		for (var j = 0; j < count; j++) {
			list.push(new QRRSBlock(totalCount, dataCount) );	
		}
	}
	
	return list;
};

QRRSBlock.getRsBlockTable = function(typeNumber, errorCorrectLevel) {

	switch(errorCorrectLevel) {
	case QRErrorCorrectLevel.L :
		return QRRSBlock.RS_BLOCK_TABLE[(typeNumber - 1) * 4 + 0];
	case QRErrorCorrectLevel.M :
		return QRRSBlock.RS_BLOCK_TABLE[(typeNumber - 1) * 4 + 1];
	case QRErrorCorrectLevel.Q :
		return QRRSBlock.RS_BLOCK_TABLE[(typeNumber - 1) * 4 + 2];
	case QRErrorCorrectLevel.H :
		return QRRSBlock.RS_BLOCK_TABLE[(typeNumber - 1) * 4 + 3];
	default :
		return undefined;
	}
};

module.exports = QRRSBlock;

},
"./QRUtil":function(module,exports,require){
var QRMode = require('./QRMode');
var QRPolynomial = require('./QRPolynomial');
var QRMath = require('./QRMath');
var QRMaskPattern = require('./QRMaskPattern');

var QRUtil = {

    PATTERN_POSITION_TABLE : [
        [],
        [6, 18],
        [6, 22],
        [6, 26],
        [6, 30],
        [6, 34],
        [6, 22, 38],
        [6, 24, 42],
        [6, 26, 46],
        [6, 28, 50],
        [6, 30, 54],        
        [6, 32, 58],
        [6, 34, 62],
        [6, 26, 46, 66],
        [6, 26, 48, 70],
        [6, 26, 50, 74],
        [6, 30, 54, 78],
        [6, 30, 56, 82],
        [6, 30, 58, 86],
        [6, 34, 62, 90],
        [6, 28, 50, 72, 94],
        [6, 26, 50, 74, 98],
        [6, 30, 54, 78, 102],
        [6, 28, 54, 80, 106],
        [6, 32, 58, 84, 110],
        [6, 30, 58, 86, 114],
        [6, 34, 62, 90, 118],
        [6, 26, 50, 74, 98, 122],
        [6, 30, 54, 78, 102, 126],
        [6, 26, 52, 78, 104, 130],
        [6, 30, 56, 82, 108, 134],
        [6, 34, 60, 86, 112, 138],
        [6, 30, 58, 86, 114, 142],
        [6, 34, 62, 90, 118, 146],
        [6, 30, 54, 78, 102, 126, 150],
        [6, 24, 50, 76, 102, 128, 154],
        [6, 28, 54, 80, 106, 132, 158],
        [6, 32, 58, 84, 110, 136, 162],
        [6, 26, 54, 82, 110, 138, 166],
        [6, 30, 58, 86, 114, 142, 170]
    ],

    G15 : (1 << 10) | (1 << 8) | (1 << 5) | (1 << 4) | (1 << 2) | (1 << 1) | (1 << 0),
    G18 : (1 << 12) | (1 << 11) | (1 << 10) | (1 << 9) | (1 << 8) | (1 << 5) | (1 << 2) | (1 << 0),
    G15_MASK : (1 << 14) | (1 << 12) | (1 << 10)    | (1 << 4) | (1 << 1),

    getBCHTypeInfo : function(data) {
        var d = data << 10;
        while (QRUtil.getBCHDigit(d) - QRUtil.getBCHDigit(QRUtil.G15) >= 0) {
            d ^= (QRUtil.G15 << (QRUtil.getBCHDigit(d) - QRUtil.getBCHDigit(QRUtil.G15) ) );    
        }
        return ( (data << 10) | d) ^ QRUtil.G15_MASK;
    },

    getBCHTypeNumber : function(data) {
        var d = data << 12;
        while (QRUtil.getBCHDigit(d) - QRUtil.getBCHDigit(QRUtil.G18) >= 0) {
            d ^= (QRUtil.G18 << (QRUtil.getBCHDigit(d) - QRUtil.getBCHDigit(QRUtil.G18) ) );    
        }
        return (data << 12) | d;
    },

    getBCHDigit : function(data) {

        var digit = 0;

        while (data !== 0) {
            digit++;
            data >>>= 1;
        }

        return digit;
    },

    getPatternPosition : function(typeNumber) {
        return QRUtil.PATTERN_POSITION_TABLE[typeNumber - 1];
    },

    getMask : function(maskPattern, i, j) {
        
        switch (maskPattern) {
            
        case QRMaskPattern.PATTERN000 : return (i + j) % 2 === 0;
        case QRMaskPattern.PATTERN001 : return i % 2 === 0;
        case QRMaskPattern.PATTERN010 : return j % 3 === 0;
        case QRMaskPattern.PATTERN011 : return (i + j) % 3 === 0;
        case QRMaskPattern.PATTERN100 : return (Math.floor(i / 2) + Math.floor(j / 3) ) % 2 === 0;
        case QRMaskPattern.PATTERN101 : return (i * j) % 2 + (i * j) % 3 === 0;
        case QRMaskPattern.PATTERN110 : return ( (i * j) % 2 + (i * j) % 3) % 2 === 0;
        case QRMaskPattern.PATTERN111 : return ( (i * j) % 3 + (i + j) % 2) % 2 === 0;

        default :
            throw new Error("bad maskPattern:" + maskPattern);
        }
    },

    getErrorCorrectPolynomial : function(errorCorrectLength) {

        var a = new QRPolynomial([1], 0);

        for (var i = 0; i < errorCorrectLength; i++) {
            a = a.multiply(new QRPolynomial([1, QRMath.gexp(i)], 0) );
        }

        return a;
    },

    getLengthInBits : function(mode, type) {

        if (1 <= type && type < 10) {

            // 1 - 9

            switch(mode) {
            case QRMode.MODE_NUMBER     : return 10;
            case QRMode.MODE_ALPHA_NUM  : return 9;
            case QRMode.MODE_8BIT_BYTE  : return 8;
            case QRMode.MODE_KANJI      : return 8;
            default :
                throw new Error("mode:" + mode);
            }

        } else if (type < 27) {

            // 10 - 26

            switch(mode) {
            case QRMode.MODE_NUMBER     : return 12;
            case QRMode.MODE_ALPHA_NUM  : return 11;
            case QRMode.MODE_8BIT_BYTE  : return 16;
            case QRMode.MODE_KANJI      : return 10;
            default :
                throw new Error("mode:" + mode);
            }

        } else if (type < 41) {

            // 27 - 40

            switch(mode) {
            case QRMode.MODE_NUMBER     : return 14;
            case QRMode.MODE_ALPHA_NUM  : return 13;
            case QRMode.MODE_8BIT_BYTE  : return 16;
            case QRMode.MODE_KANJI      : return 12;
            default :
                throw new Error("mode:" + mode);
            }

        } else {
            throw new Error("type:" + type);
        }
    },

    getLostPoint : function(qrCode) {
        
        var moduleCount = qrCode.getModuleCount();
        var lostPoint = 0;
        var row = 0; 
        var col = 0;

        
        // LEVEL1
        
        for (row = 0; row < moduleCount; row++) {

            for (col = 0; col < moduleCount; col++) {

                var sameCount = 0;
                var dark = qrCode.isDark(row, col);

                for (var r = -1; r <= 1; r++) {

                    if (row + r < 0 || moduleCount <= row + r) {
                        continue;
                    }

                    for (var c = -1; c <= 1; c++) {

                        if (col + c < 0 || moduleCount <= col + c) {
                            continue;
                        }

                        if (r === 0 && c === 0) {
                            continue;
                        }

                        if (dark === qrCode.isDark(row + r, col + c) ) {
                            sameCount++;
                        }
                    }
                }

                if (sameCount > 5) {
                    lostPoint += (3 + sameCount - 5);
                }
            }
        }

        // LEVEL2

        for (row = 0; row < moduleCount - 1; row++) {
            for (col = 0; col < moduleCount - 1; col++) {
                var count = 0;
                if (qrCode.isDark(row,     col    ) ) count++;
                if (qrCode.isDark(row + 1, col    ) ) count++;
                if (qrCode.isDark(row,     col + 1) ) count++;
                if (qrCode.isDark(row + 1, col + 1) ) count++;
                if (count === 0 || count === 4) {
                    lostPoint += 3;
                }
            }
        }

        // LEVEL3

        for (row = 0; row < moduleCount; row++) {
            for (col = 0; col < moduleCount - 6; col++) {
                if (qrCode.isDark(row, col) && 
                        !qrCode.isDark(row, col + 1) && 
                         qrCode.isDark(row, col + 2) && 
                         qrCode.isDark(row, col + 3) && 
                         qrCode.isDark(row, col + 4) && 
                        !qrCode.isDark(row, col + 5) && 
                         qrCode.isDark(row, col + 6) ) {
                    lostPoint += 40;
                }
            }
        }

        for (col = 0; col < moduleCount; col++) {
            for (row = 0; row < moduleCount - 6; row++) {
                if (qrCode.isDark(row, col) &&
                        !qrCode.isDark(row + 1, col) &&
                         qrCode.isDark(row + 2, col) &&
                         qrCode.isDark(row + 3, col) &&
                         qrCode.isDark(row + 4, col) &&
                        !qrCode.isDark(row + 5, col) &&
                         qrCode.isDark(row + 6, col) ) {
                    lostPoint += 40;
                }
            }
        }

        // LEVEL4
        
        var darkCount = 0;

        for (col = 0; col < moduleCount; col++) {
            for (row = 0; row < moduleCount; row++) {
                if (qrCode.isDark(row, col) ) {
                    darkCount++;
                }
            }
        }
        
        var ratio = Math.abs(100 * darkCount / moduleCount / moduleCount - 50) / 5;
        lostPoint += ratio * 10;

        return lostPoint;       
    }

};

module.exports = QRUtil;

},
"./index":function(module,exports,require){
//---------------------------------------------------------------------
// QRCode for JavaScript
//
// Copyright (c) 2009 Kazuhiko Arase
//
// URL: http://www.d-project.com/
//
// Licensed under the MIT license:
//   http://www.opensource.org/licenses/mit-license.php
//
// The word "QR Code" is registered trademark of 
// DENSO WAVE INCORPORATED
//   http://www.denso-wave.com/qrcode/faqpatent-e.html
//
//---------------------------------------------------------------------
// Modified to work in node for this project (and some refactoring)
//---------------------------------------------------------------------

var QR8bitByte = require('./QR8bitByte');
var QRUtil = require('./QRUtil');
var QRPolynomial = require('./QRPolynomial');
var QRRSBlock = require('./QRRSBlock');
var QRBitBuffer = require('./QRBitBuffer');

function QRCode(typeNumber, errorCorrectLevel) {
	this.typeNumber = typeNumber;
	this.errorCorrectLevel = errorCorrectLevel;
	this.modules = null;
	this.moduleCount = 0;
	this.dataCache = null;
	this.dataList = [];
}

QRCode.prototype = {
	
	addData : function(data) {
		var newData = new QR8bitByte(data);
		this.dataList.push(newData);
		this.dataCache = null;
	},
	
	isDark : function(row, col) {
		if (row < 0 || this.moduleCount <= row || col < 0 || this.moduleCount <= col) {
			throw new Error(row + "," + col);
		}
		return this.modules[row][col];
	},

	getModuleCount : function() {
		return this.moduleCount;
	},
	
	make : function() {
		// Calculate automatically typeNumber if provided is < 1
		if (this.typeNumber < 1 ){
			var typeNumber = 1;
			for (typeNumber = 1; typeNumber < 40; typeNumber++) {
				var rsBlocks = QRRSBlock.getRSBlocks(typeNumber, this.errorCorrectLevel);

				var buffer = new QRBitBuffer();
				var totalDataCount = 0;
				for (var i = 0; i < rsBlocks.length; i++) {
					totalDataCount += rsBlocks[i].dataCount;
				}

				for (var x = 0; x < this.dataList.length; x++) {
					var data = this.dataList[x];
					buffer.put(data.mode, 4);
					buffer.put(data.getLength(), QRUtil.getLengthInBits(data.mode, typeNumber) );
					data.write(buffer);
				}
				if (buffer.getLengthInBits() <= totalDataCount * 8)
					break;
			}
			this.typeNumber = typeNumber;
		}
		this.makeImpl(false, this.getBestMaskPattern() );
	},
	
	makeImpl : function(test, maskPattern) {
		
		this.moduleCount = this.typeNumber * 4 + 17;
		this.modules = new Array(this.moduleCount);
		
		for (var row = 0; row < this.moduleCount; row++) {
			
			this.modules[row] = new Array(this.moduleCount);
			
			for (var col = 0; col < this.moduleCount; col++) {
				this.modules[row][col] = null;//(col + row) % 3;
			}
		}
	
		this.setupPositionProbePattern(0, 0);
		this.setupPositionProbePattern(this.moduleCount - 7, 0);
		this.setupPositionProbePattern(0, this.moduleCount - 7);
		this.setupPositionAdjustPattern();
		this.setupTimingPattern();
		this.setupTypeInfo(test, maskPattern);
		
		if (this.typeNumber >= 7) {
			this.setupTypeNumber(test);
		}
	
		if (this.dataCache === null) {
			this.dataCache = QRCode.createData(this.typeNumber, this.errorCorrectLevel, this.dataList);
		}
	
		this.mapData(this.dataCache, maskPattern);
	},

	setupPositionProbePattern : function(row, col)  {
		
		for (var r = -1; r <= 7; r++) {
			
			if (row + r <= -1 || this.moduleCount <= row + r) continue;
			
			for (var c = -1; c <= 7; c++) {
				
				if (col + c <= -1 || this.moduleCount <= col + c) continue;
				
				if ( (0 <= r && r <= 6 && (c === 0 || c === 6) ) || 
                     (0 <= c && c <= 6 && (r === 0 || r === 6) ) || 
                     (2 <= r && r <= 4 && 2 <= c && c <= 4) ) {
					this.modules[row + r][col + c] = true;
				} else {
					this.modules[row + r][col + c] = false;
				}
			}		
		}		
	},
	
	getBestMaskPattern : function() {
	
		var minLostPoint = 0;
		var pattern = 0;
	
		for (var i = 0; i < 8; i++) {
			
			this.makeImpl(true, i);
	
			var lostPoint = QRUtil.getLostPoint(this);
	
			if (i === 0 || minLostPoint >  lostPoint) {
				minLostPoint = lostPoint;
				pattern = i;
			}
		}
	
		return pattern;
	},
	
	createMovieClip : function(target_mc, instance_name, depth) {
	
		var qr_mc = target_mc.createEmptyMovieClip(instance_name, depth);
		var cs = 1;
	
		this.make();

		for (var row = 0; row < this.modules.length; row++) {
			
			var y = row * cs;
			
			for (var col = 0; col < this.modules[row].length; col++) {
	
				var x = col * cs;
				var dark = this.modules[row][col];
			
				if (dark) {
					qr_mc.beginFill(0, 100);
					qr_mc.moveTo(x, y);
					qr_mc.lineTo(x + cs, y);
					qr_mc.lineTo(x + cs, y + cs);
					qr_mc.lineTo(x, y + cs);
					qr_mc.endFill();
				}
			}
		}
		
		return qr_mc;
	},

	setupTimingPattern : function() {
		
		for (var r = 8; r < this.moduleCount - 8; r++) {
			if (this.modules[r][6] !== null) {
				continue;
			}
			this.modules[r][6] = (r % 2 === 0);
		}
	
		for (var c = 8; c < this.moduleCount - 8; c++) {
			if (this.modules[6][c] !== null) {
				continue;
			}
			this.modules[6][c] = (c % 2 === 0);
		}
	},
	
	setupPositionAdjustPattern : function() {
	
		var pos = QRUtil.getPatternPosition(this.typeNumber);
		
		for (var i = 0; i < pos.length; i++) {
		
			for (var j = 0; j < pos.length; j++) {
			
				var row = pos[i];
				var col = pos[j];
				
				if (this.modules[row][col] !== null) {
					continue;
				}
				
				for (var r = -2; r <= 2; r++) {
				
					for (var c = -2; c <= 2; c++) {
					
						if (Math.abs(r) === 2 || 
                            Math.abs(c) === 2 ||
                            (r === 0 && c === 0) ) {
							this.modules[row + r][col + c] = true;
						} else {
							this.modules[row + r][col + c] = false;
						}
					}
				}
			}
		}
	},
	
	setupTypeNumber : function(test) {
	
		var bits = QRUtil.getBCHTypeNumber(this.typeNumber);
        var mod;
	
		for (var i = 0; i < 18; i++) {
			mod = (!test && ( (bits >> i) & 1) === 1);
			this.modules[Math.floor(i / 3)][i % 3 + this.moduleCount - 8 - 3] = mod;
		}
	
		for (var x = 0; x < 18; x++) {
			mod = (!test && ( (bits >> x) & 1) === 1);
			this.modules[x % 3 + this.moduleCount - 8 - 3][Math.floor(x / 3)] = mod;
		}
	},
	
	setupTypeInfo : function(test, maskPattern) {
	
		var data = (this.errorCorrectLevel << 3) | maskPattern;
		var bits = QRUtil.getBCHTypeInfo(data);
        var mod;
	
		// vertical		
		for (var v = 0; v < 15; v++) {
	
			mod = (!test && ( (bits >> v) & 1) === 1);
	
			if (v < 6) {
				this.modules[v][8] = mod;
			} else if (v < 8) {
				this.modules[v + 1][8] = mod;
			} else {
				this.modules[this.moduleCount - 15 + v][8] = mod;
			}
		}
	
		// horizontal
		for (var h = 0; h < 15; h++) {
	
			mod = (!test && ( (bits >> h) & 1) === 1);
			
			if (h < 8) {
				this.modules[8][this.moduleCount - h - 1] = mod;
			} else if (h < 9) {
				this.modules[8][15 - h - 1 + 1] = mod;
			} else {
				this.modules[8][15 - h - 1] = mod;
			}
		}
	
		// fixed module
		this.modules[this.moduleCount - 8][8] = (!test);
	
	},
	
	mapData : function(data, maskPattern) {
		
		var inc = -1;
		var row = this.moduleCount - 1;
		var bitIndex = 7;
		var byteIndex = 0;
		
		for (var col = this.moduleCount - 1; col > 0; col -= 2) {
	
			if (col === 6) col--;
	
			while (true) {
	
				for (var c = 0; c < 2; c++) {
					
					if (this.modules[row][col - c] === null) {
						
						var dark = false;
	
						if (byteIndex < data.length) {
							dark = ( ( (data[byteIndex] >>> bitIndex) & 1) === 1);
						}
	
						var mask = QRUtil.getMask(maskPattern, row, col - c);
	
						if (mask) {
							dark = !dark;
						}
						
						this.modules[row][col - c] = dark;
						bitIndex--;
	
						if (bitIndex === -1) {
							byteIndex++;
							bitIndex = 7;
						}
					}
				}
								
				row += inc;
	
				if (row < 0 || this.moduleCount <= row) {
					row -= inc;
					inc = -inc;
					break;
				}
			}
		}
		
	}

};

QRCode.PAD0 = 0xEC;
QRCode.PAD1 = 0x11;

QRCode.createData = function(typeNumber, errorCorrectLevel, dataList) {
	
	var rsBlocks = QRRSBlock.getRSBlocks(typeNumber, errorCorrectLevel);
	
	var buffer = new QRBitBuffer();
	
	for (var i = 0; i < dataList.length; i++) {
		var data = dataList[i];
		buffer.put(data.mode, 4);
		buffer.put(data.getLength(), QRUtil.getLengthInBits(data.mode, typeNumber) );
		data.write(buffer);
	}

	// calc num max data.
	var totalDataCount = 0;
	for (var x = 0; x < rsBlocks.length; x++) {
		totalDataCount += rsBlocks[x].dataCount;
	}

	if (buffer.getLengthInBits() > totalDataCount * 8) {
		throw new Error("code length overflow. (" + 
            buffer.getLengthInBits() + 
            ">" +  
            totalDataCount * 8 + 
            ")");
	}

	// end code
	if (buffer.getLengthInBits() + 4 <= totalDataCount * 8) {
		buffer.put(0, 4);
	}

	// padding
	while (buffer.getLengthInBits() % 8 !== 0) {
		buffer.putBit(false);
	}

	// padding
	while (true) {
		
		if (buffer.getLengthInBits() >= totalDataCount * 8) {
			break;
		}
		buffer.put(QRCode.PAD0, 8);
		
		if (buffer.getLengthInBits() >= totalDataCount * 8) {
			break;
		}
		buffer.put(QRCode.PAD1, 8);
	}

	return QRCode.createBytes(buffer, rsBlocks);
};

QRCode.createBytes = function(buffer, rsBlocks) {

	var offset = 0;
	
	var maxDcCount = 0;
	var maxEcCount = 0;
	
	var dcdata = new Array(rsBlocks.length);
	var ecdata = new Array(rsBlocks.length);
	
	for (var r = 0; r < rsBlocks.length; r++) {

		var dcCount = rsBlocks[r].dataCount;
		var ecCount = rsBlocks[r].totalCount - dcCount;

		maxDcCount = Math.max(maxDcCount, dcCount);
		maxEcCount = Math.max(maxEcCount, ecCount);
		
		dcdata[r] = new Array(dcCount);
		
		for (var i = 0; i < dcdata[r].length; i++) {
			dcdata[r][i] = 0xff & buffer.buffer[i + offset];
		}
		offset += dcCount;
		
		var rsPoly = QRUtil.getErrorCorrectPolynomial(ecCount);
		var rawPoly = new QRPolynomial(dcdata[r], rsPoly.getLength() - 1);

		var modPoly = rawPoly.mod(rsPoly);
		ecdata[r] = new Array(rsPoly.getLength() - 1);
		for (var x = 0; x < ecdata[r].length; x++) {
            var modIndex = x + modPoly.getLength() - ecdata[r].length;
			ecdata[r][x] = (modIndex >= 0)? modPoly.get(modIndex) : 0;
		}

	}
	
	var totalCodeCount = 0;
	for (var y = 0; y < rsBlocks.length; y++) {
		totalCodeCount += rsBlocks[y].totalCount;
	}

	var data = new Array(totalCodeCount);
	var index = 0;

	for (var z = 0; z < maxDcCount; z++) {
		for (var s = 0; s < rsBlocks.length; s++) {
			if (z < dcdata[s].length) {
				data[index++] = dcdata[s][z];
			}
		}
	}

	for (var xx = 0; xx < maxEcCount; xx++) {
		for (var t = 0; t < rsBlocks.length; t++) {
			if (xx < ecdata[t].length) {
				data[index++] = ecdata[t][xx];
			}
		}
	}

	return data;

};

module.exports = QRCode;

}},cache={};function req(n){if(!cache[n]){const m={exports:{}};cache[n]=m;modules[n](m,m.exports,req);}return cache[n].exports;}const QR=req("./index");window.SALPairQR={draw(canvas,value){const q=new QR(-1,0);q.addData(value);q.make();const n=q.getModuleCount(),s=5;canvas.width=canvas.height=(n+8)*s;const c=canvas.getContext("2d");c.fillStyle="#fff";c.fillRect(0,0,canvas.width,canvas.height);c.fillStyle="#000";for(let y=0;y<n;y++)for(let x=0;x<n;x++)if(q.isDark(y,x))c.fillRect((x+4)*s,(y+4)*s,s,s);}};})();
/* Optional local encrypted backup; no server upload or login prompt. */
(()=>{
const sub=crypto.subtle, enc=new TextEncoder(), dec=new TextDecoder();
const b64=x=>btoa(String.fromCharCode(...new Uint8Array(x))), un=x=>Uint8Array.from(atob(x),c=>c.charCodeAt(0));
const hex=x=>Array.from(new Uint8Array(x),v=>v.toString(16).padStart(2,'0')).join('');
async function key(code){if(!/^[0-9a-f]{64}$/i.test(code))throw Error('Recovery Key muss 64 Hex-Zeichen enthalten.');return sub.importKey('raw',Uint8Array.from(code.match(/../g),v=>parseInt(v,16)),{name:'AES-GCM'},false,['encrypt','decrypt']);}
const aad=(me,id)=>enc.encode(JSON.stringify(['SAL-backup-v1',me,id]));
async function backup(me,d){
 const code=hex(crypto.getRandomValues(new Uint8Array(32))),iv=crypto.getRandomValues(new Uint8Array(12));
 const rows=[{id:d.device_id,k:d.k},...await window.SALCryptoText.archivedKeys(me)], entries=[], seen=new Set();let skipped=0;
 for(const row of rows){if(seen.has(row.id))continue;seen.add(row.id);if(!row.k.privateKey.extractable){skipped++;continue;}entries.push({device:row.id,jwk:await sub.exportKey('jwk',row.k.privateKey)});}
 if(!entries.length)throw Error('Keine exportierbaren Schlüssel vorhanden.');
 const ct=await sub.encrypt({name:'AES-GCM',iv,additionalData:enc.encode(JSON.stringify(['SAL-backup-v2',me]))},await key(code),enc.encode(JSON.stringify(entries)));
 const bytes=new Uint8Array(ct);let raw='';for(let i=0;i<bytes.length;i+=8192)raw+=String.fromCharCode(...bytes.subarray(i,i+8192));
 return {code,count:entries.length,skipped,file:{version:2,account:me,iv:b64(iv),ct:btoa(raw)}};
}
async function restore(me,file,code,current){
 if(![1,2].includes(file.version)||file.account!==me||un(file.iv).length!==12)throw Error('Ungültige Sicherung oder falsches Profil.');
 const data=JSON.parse(dec.decode(await sub.decrypt({name:'AES-GCM',iv:un(file.iv),additionalData:file.version===1?aad(me,file.device):enc.encode(JSON.stringify(['SAL-backup-v2',me]))},await key(code),un(file.ct))));
 const rows=file.version===1?[{device:file.device,jwk:data}]:data,validated=[],seen=new Set();
 if(!Array.isArray(rows)||!rows.length||rows.length>2000)throw Error('Ungültiges Schlüsselarchiv.');
 for(const {device,jwk} of rows){if(!/^[a-f0-9]{64}$/.test(device)||seen.has(device))throw Error('Ungültiger Fingerabdruck.');seen.add(device);
 const privateKey=await sub.importKey('jwk',jwk,{name:'ECDH',namedCurve:'P-256'},true,['deriveKey']);
 const publicKey=await sub.importKey('jwk',{kty:'EC',crv:'P-256',x:jwk.x,y:jwk.y,ext:true},{name:'ECDH',namedCurve:'P-256'},true,[]);
 if(hex(await sub.digest('SHA-256',await sub.exportKey('raw',publicKey)))!==device)throw Error('Fingerabdruck stimmt nicht.');validated.push({device,privateKey,publicKey});}
 for(const {device,privateKey,publicKey} of validated){if(!current())throw Error('Profil gewechselt.');if(!await window.SALCryptoText.archive(me,device))await window.SALCryptoText.archive(me,device,{privateKey,publicKey});}
}
async function show(me,api,current,root){
 root.replaceChildren(); root.className='security-center';
 const make=(parent,tag,t='',cls='')=>{const n=document.createElement(tag);n.textContent=t;if(cls)n.className=cls;parent.append(n);return n;};
 const status=make(root,'p','Geräte werden geladen …','security-status');
 const nav=make(root,'div','','security-tabs');nav.setAttribute('role','tablist');
 const content=make(root,'section','','security-content');content.setAttribute('role','tabpanel');
 const names=['Übersicht','Angemeldete Geräte','Clients & Plattformen','Verschlüsselung','Sicherung & Recovery','Geräteübertragung'];
 let d=null, devices=[], sessions=[], errors=[], pairing=null, registrationError=null, transferred=false, stopScan=()=>{}, clearQR=()=>{};
 const live=()=>current()&&root.isConnected;
 const button=(parent,t,fn)=>{const b=make(parent,'button',t,'btn-secondary');b.type='button';b.onclick=async()=>{if(!live())return;b.disabled=true;try{await fn();}catch(e){status.textContent=e.message;}finally{b.disabled=false;}};return b;};
 const table=(parent,heads,rows)=>{const wrap=make(parent,'div','','security-table-wrap'),tb=make(wrap,'table','','security-table'),tr=make(make(tb,'thead'),'tr');for(const h of heads)make(tr,'th',h);const body=make(tb,'tbody');for(const row of rows){const r=make(body,'tr');for(const v of row)make(r,'td',String(v??'—'));}if(!rows.length)make(parent,'p','Keine Einträge vorhanden.');};
 const labels={chat:'SAL Chat',video:'SAL Videos',music:'SAL Music',social:'SAL Social',unknown:'Nicht zugeordnet'};
 const date=v=>v?new Date(v).toLocaleString('de-DE'):'Nicht erfasst';
 const version=r=>r.crypto_version==='5B4/6A'?'Aktuell gemeldet (5B4/6A), nicht verifiziert':r.crypto_version? r.crypto_version+' – älter oder unbekannt':'Unbekannt';
 const tabs=names.map((n,i)=>{const b=make(nav,'button',n,'btn-secondary');b.type='button';b.setAttribute('role','tab');b.onclick=()=>render(i);return b;});
 function render(i){stopScan();clearQR();if(!live())return;tabs.forEach((b,j)=>{b.setAttribute('aria-selected',String(i===j));b.className=i===j?'btn-primary':'btn-secondary';});content.replaceChildren();make(content,'h3',names[i]);
 if(i===0){make(content,'p','Geräteverknüpfung: '+(registrationError?'Lokaler Schlüssel noch nicht bestätigt oder Registrierung fehlgeschlagen':d?'Lokaler Schlüssel registriert':'Kein lokaler Schlüssel verfügbar'));if(registrationError&&d)button(content,'Gerät sicher verknüpfen',()=>render(5));make(content,'p','Experimentelle Ende-zu-Ende-Verschlüsselung · Referenzversion 5B4/6A');table(content,['Bereich','Status'],[['Aktive SAL-Chat-Sitzungen',sessions.length],['Registrierte Schlüssel dieses Profils',devices.length],['Recovery','Freiwillig – keine Login-Abfrage'],['Geräteauthentifizierung','Noch nicht vollständig']]);}
 if(i===1){make(content,'p','Aktive SAL-Chat-Sitzungen des Hauptkontos, einschließlich eingebetteter Plattform-Clients.');table(content,['Plattform','Browser / Client','Anmeldung','Gültig bis','Status'],sessions.map(r=>[labels[r.platform]||labels.unknown,r.agent||'Nicht erfasst',date(r.created),date(r.expires),r.current?'Diese Sitzung':'Aktiv']));}
 if(i===1){for(const r of sessions.filter(r=>r.platform==='chat'&&!r.current)){button(content,'Sitzung beenden: '+(r.agent||'SAL Chat')+' · '+date(r.created),async()=>{if(!confirm('Diese SAL-Chat-Sitzung beenden?'))return;await api('/api/security/sessions/'+r.session_id+'/revoke',{method:'POST'});sessions=(await api('/api/security/sessions')).sessions||[];render(1);});}}
 if(i===2){make(content,'p','Plattformanmeldungen sind schreibgeschützt. Angezeigt werden nur SAL-Chat-Sitzungen, keine externen Portal-Logins.');for(const [k,label] of Object.entries(labels)){const rows=sessions.filter(r=>(r.platform||'unknown')===k);if(k==='unknown'&&!rows.length)continue;const details=make(content,'details','','security-platform');details.open=rows.length>0;make(details,'summary',label+' · '+rows.length+' Sitzungen');table(details,['Client','Anmeldung','Verschlüsselung','Zuletzt gemeldet'],rows.map(r=>[r.agent||'Nicht erfasst',date(r.created),version(r),date(r.crypto_seen)]));}}
 if(i===3){make(content,'p','Geräteschlüssel des ausgewählten Profils. Ein registrierter Schlüssel ist kein Nachweis einer aktiven Sitzung.');table(content,['Fingerabdruck','Gerät'],devices.map(v=>[v.device_id,v.device_id===d?.device_id?'Dieses Gerät':'Registriert']));if(d)for(const v of devices.filter(v=>v.device_id!==d.device_id)){button(content,'Schlüssel widerrufen: '+v.device_id.slice(0,16)+'…',async()=>{if(!confirm('Schlüssel dauerhaft widerrufen? Alte Nachrichten bleiben auf dem Gerät.'))return;await api('/api/crypto/revoke/'+v.device_id,{method:'POST'});devices=(await api('/api/crypto/exchange/'+me)).devices||[];render(3);});}if(d)button(content,'Eigene Geräteschlüssel vergleichen',()=>window.SALCryptoText.inspect(me,me,api,live));}
 if(i===5){
 make(content,'p','Gerätebestätigung über ein vorhandenes Gerät. Kein Recovery Key. Verbindungscode nur privat teilen.');
 if(!d){make(content,'p','Lokaler Schlüssel nicht verfügbar.');return;}
 make(content,'h3','Smart Key Sync');
 make(content,'p','Einmalig ein eigenes Zielgerät freigeben. Danach wird der aktuelle exportierbare Schlüssel verschlüsselt im Hintergrund übertragen. Nur eigene Geräte nach Fingerabdruckvergleich freigeben.');
 for(const v of devices.filter(v=>v.device_id!==d.device_id)){
 const k='sal-key-sync:'+me+':'+d.device_id+':'+v.device_id;
 button(content,(localStorage.getItem(k)?'Freigabe beenden: ':'Schlüsselübertragung erlauben: ')+v.device_id.slice(0,16)+'…',async()=>{
 if(localStorage.getItem(k))localStorage.removeItem(k);else if(confirm('Ist dies dein eigenes Gerät? Fingerabdruck unabhängig vergleichen: '+v.device_id))localStorage.setItem(k,'1');render(5);
 });}
 make(content,'h3','1. Neues Gerät');
 button(content,'Verbindungscode erstellen',async()=>{const r=await api('/api/crypto/pair/start',{method:'POST',body:{account_id:me,device_id:d.device_id,public_key:d.public_key}});pairing={ticket:r.ticket,secret:hex(crypto.getRandomValues(new Uint8Array(32))),expires:Date.now()+300000};render(5);});
 if(pairing&&pairing.expires>Date.now()){
 const out=make(content,'input');out.readOnly=true;out.value=pairing.ticket+'.'+pairing.secret;
 const canvas=make(content,'canvas');canvas.style.maxWidth='100%';canvas.setAttribute('aria-label','Privater Geräte-Verbindungscode');window.SALPairQR.draw(canvas,out.value);
 const expiry=pairing.expires;const timer=setTimeout(()=>{out.value='';canvas.remove();if(live())status.textContent='Verbindungscode abgelaufen.';},Math.max(0,expiry-Date.now()));clearQR=()=>{clearTimeout(timer);canvas.remove();out.value='';};
 make(content,'p','QR-Code nur dem eigenen vorhandenen Gerät zeigen. Nicht als Screenshot teilen.');
 make(content,'p','Fingerabdruck dieses Geräts: '+d.device_id);
 const activePair=pairing;let busy=false;const retrieve=async()=>{if(busy||!live()||pairing!==activePair||!out.isConnected||Date.now()>=activePair.expires)return;busy=true;try{const r=await api('/api/crypto/pair/status/'+activePair.ticket);if(!live()||pairing!==activePair||!out.isConnected)return;if(!r.approved){status.textContent='Warte auf Bestätigung.';return;}if(r.target!==d.device_id)throw Error('Falsches Zielgerät.');if(r.packet){const x=JSON.parse(r.packet);const jwk=JSON.parse(dec.decode(await sub.decrypt({name:'AES-GCM',iv:un(x.iv),additionalData:enc.encode(JSON.stringify(['SAL-pair-transfer',me,pairing.ticket,d.device_id,x.device]))},await key(pairing.secret),un(x.ct))));const privateKey=await sub.importKey('jwk',jwk,{name:'ECDH',namedCurve:'P-256'},false,['deriveKey']);const publicKey=await sub.importKey('jwk',{kty:'EC',crv:'P-256',x:jwk.x,y:jwk.y,ext:true},{name:'ECDH',namedCurve:'P-256'},true,[]);if(hex(await sub.digest('SHA-256',await sub.exportKey('raw',publicKey)))!==x.device)throw Error('Fingerabdruck stimmt nicht.');if(!live())return;await window.SALCryptoText.archive(me,x.device,{privateKey,publicKey});transferred=true;}if(!live()||pairing!==activePair||!out.isConnected)return;await window.SALCryptoText.device(me,api);registrationError=null;pairing=null;devices=(await api('/api/crypto/exchange/'+me)).devices||[];render(5);status.textContent=transferred?'Gerät bestätigt und bisheriger Schlüssel lokal gespeichert. Chat neu öffnen.':'Gerät bestätigt. Kein bisheriger Schlüssel übertragen. Chat neu öffnen.';}finally{busy=false;}};button(content,'Bestätigung abrufen',retrieve);const poll=setInterval(()=>{if(!live()||!out.isConnected||pairing!==activePair||Date.now()>=activePair.expires){clearInterval(poll);return;}retrieve().catch(e=>{clearInterval(poll);if(live())status.textContent=e.message;});},3000);const previousClear=clearQR;clearQR=()=>{clearInterval(poll);previousClear();};}
 make(content,'h3','2. Vorhandenes Gerät');
 const input=make(content,'input');input.type='password';input.placeholder='Verbindungscode';input.autocomplete='off';
 const video=make(content,'video');video.hidden=true;video.playsInline=true;video.muted=true;video.style.maxWidth='100%';
 button(content,'QR-Code mit Kamera scannen',async()=>{
 if(!window.BarcodeDetector||!navigator.mediaDevices?.getUserMedia)throw Error('QR-Kamera in diesem Browser nicht verfügbar. Bitte Verbindungscode manuell eingeben.');
 const formats=await BarcodeDetector.getSupportedFormats();if(!formats.includes('qr_code'))throw Error('QR-Scan nicht unterstützt. Bitte Code eingeben.');
 stopScan();let stopped=false,stream=null,timer=null;const observer=new MutationObserver(()=>{if(!live()||!video.isConnected)stop();});
 function stop(){stopped=true;clearTimeout(timer);observer.disconnect();stream?.getTracks().forEach(t=>t.stop());video.srcObject=null;video.hidden=true;}
 stopScan=stop;observer.observe(document.body,{childList:true,subtree:true});
 try{stream=await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'}},audio:false});if(stopped||!live()||!video.isConnected){stop();return;}video.srcObject=stream;video.hidden=false;await video.play();const detector=new BarcodeDetector({formats:['qr_code']});
 async function scan(){if(stopped||!live()||!video.isConnected){stop();return;}try{const results=await detector.detect(video);if(stopped)return;const match=results.find(r=>/^[a-f0-9]{64}\.[a-f0-9]{64}$/.test(r.rawValue));if(match){input.value=match.rawValue;stop();status.textContent='QR-Code erkannt. Bitte Gerät und Fingerabdruck bestätigen.';return;}timer=setTimeout(scan,250);}catch(e){stop();status.textContent='QR-Scan fehlgeschlagen: '+e.message;}}scan();}catch(e){stop();throw e;}
 });button(content,'Kamera stoppen',async()=>stopScan());
 button(content,'Neues Gerät bestätigen',async()=>{const [ticket,secret,...rest]=input.value.trim().split('.');if(rest.length||!/^[a-f0-9]{64}$/.test(ticket||'')||!/^[a-f0-9]{64}$/.test(secret||''))throw Error('Ungültiger Verbindungscode.');const r=await api('/api/crypto/pair/challenge',{method:'POST',body:{ticket,approver:d.device_id}});if(!confirm('Fingerabdruck auf dem neuen Gerät unabhängig vergleichen: '+r.target))return;const pub=await sub.importKey('raw',un(r.public_key),{name:'ECDH',namedCurve:'P-256'},false,[]);const hk=await sub.deriveKey({name:'ECDH',public:pub},d.k.privateKey,{name:'HMAC',hash:'SHA-256',length:256},false,['sign']);const proof=hex(await sub.sign('HMAC',hk,enc.encode('SAL-pair-v1:'+ticket+':'+r.target)));let packet='';if(d.k.privateKey.extractable&&confirm('Auch den exportierbaren bisherigen Nachrichtenschlüssel übertragen?')){const iv=crypto.getRandomValues(new Uint8Array(12));const jwk=await sub.exportKey('jwk',d.k.privateKey);const ct=await sub.encrypt({name:'AES-GCM',iv,additionalData:enc.encode(JSON.stringify(['SAL-pair-transfer',me,ticket,r.target,d.device_id]))},await key(secret),enc.encode(JSON.stringify(jwk)));packet=JSON.stringify({device:d.device_id,iv:b64(iv),ct:b64(ct)});}if(!live())return;await api('/api/crypto/pair/approve',{method:'POST',body:{ticket,approver:d.device_id,proof,packet}});input.value='';status.textContent='Gerät bestätigt. Auf dem neuen Gerät Bestätigung abrufen.';});
 make(content,'p','Nicht exportierbare Altschlüssel bleiben auf dem bisherigen Gerät. QR-Scan benötigt einen kompatiblen Browser und HTTPS. Manuelle Eingabe bleibt verfügbar.');
 }
 if(i===4){make(content,'p','Sicherung und Recovery Key getrennt aufbewahren. Kein Upload. Keine Abfrage beim Login.');if(d)button(content,'Recovery Key und Schlüsselarchiv sichern',async()=>{const r=await backup(me,d);if(!live())return;const field=make(content,'input');field.readOnly=true;field.value=r.code;make(content,'p',r.count+' Schlüssel gesichert; '+r.skipped+' nicht exportierbar. Recovery Key separat speichern.');const url=URL.createObjectURL(new Blob([JSON.stringify(r.file)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='SAL-Chat-Recovery.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});else make(content,'p','Der vorhandene Schlüssel ist nicht exportierbar oder nicht verfügbar. Keine rückwirkende Sicherung möglich.');make(content,'h3','Sicherung wiederherstellen');const f=make(content,'input');f.type='file';f.accept='.json';const c=make(content,'input');c.type='password';c.placeholder='Recovery Key';c.autocomplete='off';button(content,'Sicherung wiederherstellen',async()=>{if(!f.files[0]||f.files[0].size>2097152)throw Error('Bitte gültige Sicherungsdatei auswählen.');await restore(me,JSON.parse(await f.files[0].text()),c.value,live);c.value='';status.textContent='Schlüssel lokal wiederhergestellt. Chat neu öffnen.';});}
 }
 try{d=await window.SALCryptoText.device(me,api,true);try{await window.SALCryptoText.device(me,api);}catch(e){registrationError=e.message;errors.push(e.message);}devices=(await api('/api/crypto/exchange/'+me)).devices||[];}catch(e){errors.push('Schlüssel: '+e.message);}
 try{sessions=(await api('/api/security/sessions')).sessions||[];}catch(e){errors.push('Sitzungen: '+e.message);}
 if(!live())return;status.textContent=errors.join(' · ')||'Sicherheitscenter · Recovery freiwillig';render(registrationError&&d&&devices.length?5:0);
}
window.SALCryptoRecovery={show};
})();

;(()=>{
 let busy=false, panel=null, shown='', next=0;
 const hex=b=>Array.from(new Uint8Array(b),x=>x.toString(16).padStart(2,'0')).join('');
 const clear=()=>{panel?.remove();panel=null;shown='';};
 async function poll(){
  const bridge=window.SALAppBridge, me=Number(bridge?.getMe()?.id); if(!me){clear();return;} if(busy||Date.now()<next)return;
  busy=true;
  try{
   const api=bridge.api, d=await window.SALCryptoText.device(me,api,true);
   const keys=await api('/api/crypto/exchange/'+me);
   if(!keys.devices?.some(x=>x.device_id===d.device_id)){clear();return;}
   const r=await api('/api/crypto/smart/pending');
   if(Number(bridge.getMe()?.id)!==me){clear();return;}
   const req=r.requests?.find(x=>x.target!==d.device_id);
   if(!req){clear();return;} if(shown===me+':'+req.ticket&&panel?.isConnected)return;
   clear();shown=me+':'+req.ticket;
   panel=document.createElement('section');panel.setAttribute('role','alert');panel.style.cssText='position:fixed;top:70px;right:12px;z-index:2147483640;width:min(360px,calc(100vw - 24px));box-sizing:border-box;background:#142438;color:#fff;padding:18px;border:1px solid #60a5fa;border-radius:16px;box-shadow:0 12px 40px #0008;font:14px system-ui';
   const title=document.createElement('strong');title.textContent='SAL Chat · Neue Geräteanfrage';panel.append(title);
   const msg=document.createElement('p');msg.textContent='Android möchte verbunden werden. Nur bestätigen, wenn du die Anmeldung selbst gestartet hast. Vergleiche den Fingerabdruck auf beiden Geräten: '+req.target;msg.style.overflowWrap='anywhere';panel.append(msg);
   for(const [label,deny] of [['Bestätigen',false],['Ablehnen',true]]){
    const b=document.createElement('button');b.textContent=label;b.style.cssText='margin:4px;padding:10px;border-radius:9px;border:0;background:'+(deny?'#475569':'#2563eb')+';color:white';panel.append(b);
    b.onclick=async()=>{if(busy)return;busy=true;try{
     if(Number(bridge.getMe()?.id)!==me)throw Error('Profil gewechselt');
     const c=await api('/api/crypto/pair/challenge',{method:'POST',body:{ticket:req.ticket,approver:d.device_id}});
     if(c.target!==req.target)throw Error('Falsches Zielgerät');
     const sub=crypto.subtle,pub=await sub.importKey('raw',Uint8Array.from(atob(c.public_key),x=>x.charCodeAt(0)),{name:'ECDH',namedCurve:'P-256'},false,[]);
     const hk=await sub.deriveKey({name:'ECDH',public:pub},d.k.privateKey,{name:'HMAC',hash:'SHA-256',length:256},false,['sign']);
     const proof=hex(await sub.sign('HMAC',hk,new TextEncoder().encode('SAL-pair-v1:'+req.ticket+':'+req.target)));
     if(Number(bridge.getMe()?.id)!==me)throw Error('Profil gewechselt');
     await api(deny?'/api/crypto/smart/deny':'/api/crypto/pair/approve',{method:'POST',body:{ticket:req.ticket,approver:d.device_id,proof,packet:''}});clear();bridge.toast?.(deny?'Gerät abgelehnt':'Gerät bestätigt');
    }catch(e){msg.textContent='Fehler: '+e.message;}finally{busy=false;}};
   } document.body.append(panel);
  }catch(e){next=Date.now()+15000;clear();}finally{busy=false;}
 }
 setInterval(poll,5000);window.addEventListener('focus',poll);
})();

;(()=>{
 const enc=new TextEncoder(),dec=new TextDecoder(),sub=()=>crypto.subtle;
 const un=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0)),b64=a=>btoa(String.fromCharCode(...new Uint8Array(a))),hex=a=>Array.from(new Uint8Array(a),x=>x.toString(16).padStart(2,'0')).join('');
 const aad=(me,source,target)=>enc.encode(JSON.stringify(['SAL-key-sync-v1',me,source,target]));
 const sent=new Map();let busy=false;
 async function derive(d,pub,id){const raw=un(pub);if(hex(await sub().digest('SHA-256',raw))!==id)throw Error('Fingerabdruck ungültig');return sub().deriveKey({name:'ECDH',public:await sub().importKey('raw',raw,{name:'ECDH',namedCurve:'P-256'},false,[])},d.k.privateKey,{name:'AES-GCM',length:256},false,['encrypt','decrypt']);}
 async function poll(){const bridge=window.SALAppBridge,me=Number(bridge?.getMe()?.id);if(!me||busy||document.hidden)return;busy=true;
 try{const api=bridge.api,d=await window.SALCryptoText.device(me,api,true),live=()=>Number(bridge.getMe()?.id)===me;
 const keys=(await api('/api/crypto/exchange/'+me)).devices||[];if(!live()||!keys.some(x=>x.device_id===d.device_id))return;
 const packets=(await api('/api/crypto/sync/packets/'+d.device_id)).packets||[];
 for(const p of packets){try{if(!live())return;if(await window.SALCryptoText.archive(me,p.source))continue;
 const jwk=JSON.parse(dec.decode(await sub().decrypt({name:'AES-GCM',iv:un(p.iv),additionalData:aad(me,p.source,d.device_id)},await derive(d,p.public_key,p.source),un(p.ciphertext))));
 const publicKey=await sub().importKey('jwk',{kty:'EC',crv:'P-256',x:jwk.x,y:jwk.y,ext:true},{name:'ECDH',namedCurve:'P-256'},true,[]);
 if(hex(await sub().digest('SHA-256',await sub().exportKey('raw',publicKey)))!==p.source)throw Error('Falscher Schlüssel');
 const privateKey=await sub().importKey('jwk',jwk,{name:'ECDH',namedCurve:'P-256'},false,['deriveKey']);if(!live())return;await window.SALCryptoText.archive(me,p.source,{privateKey,publicKey});bridge.toast?.('Nachrichtenschlüssel synchronisiert. Chat neu öffnen.');}catch(e){console.warn('SAL Key Sync: Paket nicht übernommen');}}
 if(!d.k.privateKey.extractable)return;
 for(const v of keys){const k='sal-key-sync:'+me+':'+d.device_id+':'+v.device_id;if(v.device_id===d.device_id||!localStorage.getItem(k)||Date.now()-(sent.get(k)||0)<3600000)continue;
 const iv=crypto.getRandomValues(new Uint8Array(12)),ciphertext=await sub().encrypt({name:'AES-GCM',iv,additionalData:aad(me,d.device_id,v.device_id)},await derive(d,v.public_key,v.device_id),enc.encode(JSON.stringify(await sub().exportKey('jwk',d.k.privateKey))));
 if(!live()||!localStorage.getItem(k))return;await api('/api/crypto/sync/packet',{method:'POST',body:{source:d.device_id,target:v.device_id,iv:b64(iv),ciphertext:b64(ciphertext)}});sent.set(k,Date.now());}
 }catch(e){console.debug('SAL Key Sync: vorübergehend nicht verfügbar');}finally{busy=false;}}
 setInterval(poll,30000);window.addEventListener('focus',poll);
})();
